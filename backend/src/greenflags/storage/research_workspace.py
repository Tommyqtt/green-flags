"""Local research workspace persistence.

The workspace is intentionally lightweight: SQLite is the durable source for
sessions, topics, chat turns, research runs, report artifacts, and short
evidence excerpts. Full crawled text is not stored by default.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import aiosqlite
import structlog

from greenflags.auth_readiness import PlatformAuthProbe, probe_cache_key, probe_cache_mono_keys
from greenflags.config import get_settings
from greenflags.schemas import (
    EvidenceChunk,
    FilteredCorpus,
    RawCorpus,
    Report,
    SearchPlan,
    WebCorpus,
)

logger = structlog.get_logger(__name__)
T = TypeVar("T")

CONTROL_TOPIC_INTENT = "__control__"


@dataclass(frozen=True)
class TopicHandle:
    id: str
    session_id: str
    title: str


@dataclass(frozen=True)
class WorkspaceContext:
    topic_id: str
    summary: str
    evidence_count: int
    report_count: int


class WorkspaceConfigurationError(RuntimeError):
    """Configured workspace selection or schema is unsafe to use."""


class WorkspaceBusyError(RuntimeError):
    """A workspace write could not acquire SQLite's immediate transaction lock."""


@dataclass(frozen=True)
class WorkspaceDiagnostic:
    path: Path
    schema: str
    session_count: int
    foreign_key_violations: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class AuthRecoveryAttemptClaim:
    logical_query_key: str
    attempt: int
    canonical_original_prompt: str
    allowed: bool
    error_code: str | None = None


_WORKSPACE_TABLES = {"sessions", "topics", "messages", "runs", "evidence_items"}
_WORKSPACE_COLUMNS = {
    "sessions": {"id", "title", "created_at", "updated_at"},
    "topics": {"id", "session_id", "title", "current_intent"},
    "messages": {"id", "session_id", "topic_id", "role", "content"},
    "runs": {"id", "session_id", "topic_id", "query", "status"},
    "evidence_items": {"id", "session_id", "topic_id", "run_id", "content_hash"},
}
_REPO_ROOT = Path(__file__).resolve().parents[4]
_WORKSPACE_CANDIDATES = (
    _REPO_ROOT / "greenflags-workspace.sqlite3",
    _REPO_ROOT / "data" / "greenflags-workspace.sqlite3",
    _REPO_ROOT / "backend" / "data" / "greenflags-workspace.sqlite3",
)


def validate_workspace_database(path: str | Path) -> WorkspaceDiagnostic:
    """Read-only validation for the selected existing workspace database."""

    resolved = Path(path).expanduser()
    if not resolved.is_absolute():
        raise WorkspaceConfigurationError("WORKSPACE_DB_PATH must be absolute")
    if not resolved.is_file() or resolved.stat().st_size == 0:
        raise WorkspaceConfigurationError(
            f"configured workspace database is missing or empty: {resolved}"
        )
    uri = f"file:{resolved}?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True) as db:
            tables = {
                str(row[0])
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if not _WORKSPACE_TABLES.issubset(tables):
                missing = sorted(_WORKSPACE_TABLES - tables)
                raise WorkspaceConfigurationError(
                    f"configured file is not a workspace schema; missing tables: {missing}"
                )
            for table, required in _WORKSPACE_COLUMNS.items():
                columns = {
                    str(row[1]) for row in db.execute(f"PRAGMA table_info({table})").fetchall()
                }
                if not required.issubset(columns):
                    missing = sorted(required - columns)
                    raise WorkspaceConfigurationError(
                        f"configured file is not a workspace schema; "
                        f"{table} missing columns: {missing}"
                    )
            violations = tuple(tuple(row) for row in db.execute("PRAGMA foreign_key_check"))
            if violations:
                raise WorkspaceConfigurationError(
                    f"workspace foreign_key_check failed: {len(violations)} violation(s)"
                )
            session_count = int(db.execute("SELECT count(*) FROM sessions").fetchone()[0])
    except sqlite3.DatabaseError as exc:
        raise WorkspaceConfigurationError(
            f"configured workspace database is unreadable: {resolved}: {exc}"
        ) from exc
    return WorkspaceDiagnostic(
        path=resolved,
        schema="workspace-v0-inferred",
        session_count=session_count,
        foreign_key_violations=violations,
    )


def workspace_candidate_diagnostics() -> list[dict[str, object]]:
    """Describe known candidates without creating, migrating, or deleting them."""

    diagnostics: list[dict[str, object]] = []
    for path in _WORKSPACE_CANDIDATES:
        try:
            result = validate_workspace_database(path)
        except WorkspaceConfigurationError as exc:
            diagnostics.append(
                {
                    "path": str(path),
                    "status": "invalid",
                    "error": str(exc),
                    "size": path.stat().st_size if path.exists() else None,
                }
            )
        else:
            diagnostics.append(
                {
                    "path": str(path),
                    "status": "valid",
                    "schema": result.schema,
                    "session_count": result.session_count,
                    "size": path.stat().st_size,
                }
            )
    return diagnostics


def validate_configured_workspace(path: str | Path) -> WorkspaceDiagnostic:
    """Validate the selected file and attach read-only candidate diagnostics on failure."""

    try:
        return validate_workspace_database(path)
    except WorkspaceConfigurationError as exc:
        candidates = json.dumps(
            workspace_candidate_diagnostics(),
            ensure_ascii=False,
            sort_keys=True,
        )
        raise WorkspaceConfigurationError(f"{exc}. Known candidates: {candidates}") from exc


def _now_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


def _stable_id(*parts: str) -> str:
    raw = "\x1f".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _short_title(query: str) -> str:
    title = " ".join(query.strip().split())
    return title[:48] or "未命名避雷主题"


def _excerpt(value: str, max_chars: int) -> str:
    text = " ".join((value or "").strip().split())
    return text[:max_chars]


class ResearchWorkspaceStore:
    """SQLite-backed sessions/topics/evidence store for follow-up research."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            settings = get_settings()
            if not settings.workspace_db_path.strip():
                candidates = json.dumps(
                    workspace_candidate_diagnostics(),
                    ensure_ascii=False,
                    sort_keys=True,
                )
                raise WorkspaceConfigurationError(
                    "WORKSPACE_DB_PATH is required and must be absolute. "
                    f"Known candidates: {candidates}"
                )
            configured = Path(settings.workspace_db_path).expanduser()
            self.max_excerpt_chars = settings.workspace_evidence_excerpt_chars
            self.retention = settings.workspace_evidence_retention
        else:
            configured = Path(db_path).expanduser()
            self.max_excerpt_chars = 240
            self.retention = "excerpt"
        if not configured.is_absolute():
            raise WorkspaceConfigurationError("WORKSPACE_DB_PATH must be absolute")
        self.db_path = configured.resolve()
        self._allow_create = db_path is not None

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        """Open a workspace connection with FK enforcement enabled."""

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("PRAGMA busy_timeout=5000")
            await db.execute("PRAGMA foreign_keys=ON")
            yield db

    async def init(self) -> None:
        if self.db_path.exists() and self.db_path.stat().st_size:
            validate_workspace_database(self.db_path)
        elif not self._allow_create:
            raise WorkspaceConfigurationError(
                f"configured workspace database does not exist: {self.db_path}"
            )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with self.connect() as db:
            await db.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    conversation_json TEXT
                );

                CREATE TABLE IF NOT EXISTS topics (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    current_intent TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES sessions(id)
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    topic_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES sessions(id),
                    FOREIGN KEY(topic_id) REFERENCES topics(id)
                );

                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    topic_id TEXT NOT NULL,
                    query TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    platforms_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    plan_json TEXT,
                    report_json TEXT,
                    audit_json TEXT,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY(session_id) REFERENCES sessions(id),
                    FOREIGN KEY(topic_id) REFERENCES topics(id)
                );

                CREATE TABLE IF NOT EXISTS evidence_items (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    topic_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    item_type TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    parent_source_id TEXT,
                    url TEXT NOT NULL DEFAULT '',
                    author_pseudonym TEXT NOT NULL DEFAULT '',
                    excerpt TEXT NOT NULL DEFAULT '',
                    content_hash TEXT NOT NULL,
                    upvotes INTEGER,
                    source_created_at TEXT,
                    observed_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(session_id) REFERENCES sessions(id),
                    FOREIGN KEY(topic_id) REFERENCES topics(id),
                    FOREIGN KEY(run_id) REFERENCES runs(id)
                );

                CREATE INDEX IF NOT EXISTS idx_messages_topic_created
                    ON messages(topic_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_runs_topic_created
                    ON runs(topic_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_evidence_topic_observed
                    ON evidence_items(topic_id, observed_at);

                CREATE TABLE IF NOT EXISTS platform_auth_probes (
                    platform TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL,
                    credential_source TEXT NOT NULL,
                    probed_at_mono REAL NOT NULL,
                    probed_at_utc TEXT NOT NULL,
                    PRIMARY KEY (platform, fingerprint)
                );

                CREATE TABLE IF NOT EXISTS auth_recovery_attempts (
                    logical_query_key TEXT PRIMARY KEY,
                    attempt INTEGER NOT NULL,
                    session_id TEXT,
                    topic_id TEXT,
                    prompt_hash TEXT,
                    canonical_original_prompt TEXT NOT NULL,
                    updated_at_utc TEXT,
                    expires_at_utc TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_auth_recovery_session_topic
                    ON auth_recovery_attempts(session_id, topic_id, updated_at_utc);
                """
            )
            await self._migrate_schema(db)
            violations = await db.execute_fetchall("PRAGMA foreign_key_check")
            if violations:
                raise WorkspaceConfigurationError(
                    f"workspace foreign_key_check failed: {len(violations)} violation(s)"
                )
            await db.commit()

    async def _migrate_schema(self, db: aiosqlite.Connection) -> None:
        """Additive schema upgrades for existing workspace databases."""

        session_cols = {
            str(row[1]) for row in await db.execute_fetchall("PRAGMA table_info(sessions)")
        }
        if "conversation_json" not in session_cols:
            await db.execute("ALTER TABLE sessions ADD COLUMN conversation_json TEXT")

    async def _immediate_write(
        self,
        operation: Callable[[aiosqlite.Connection], Awaitable[T]],
    ) -> T:
        for attempt in range(3):
            try:
                async with self.connect() as db:
                    await db.execute("BEGIN IMMEDIATE")
                    try:
                        result = await operation(db)
                    except Exception:
                        await db.rollback()
                        raise
                    await db.commit()
                    return result
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                if attempt == 2:
                    raise WorkspaceBusyError("workspace database is busy") from exc
                await asyncio.sleep(random.uniform(0.05, 0.2))
        raise AssertionError("unreachable")

    async def get_platform_auth_probe(
        self, *, platform: str, fingerprint: str
    ) -> PlatformAuthProbe | None:
        await self.init()
        for attempt in range(3):
            try:
                async with self.connect() as db:
                    rows = list(
                        await db.execute_fetchall(
                            """
                            SELECT platform, fingerprint, status, credential_source,
                                probed_at_mono, probed_at_utc
                            FROM platform_auth_probes
                            WHERE platform=? AND fingerprint=?
                            """,
                            (platform, fingerprint),
                        )
                    )
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                if attempt == 2:
                    raise WorkspaceBusyError("workspace database is busy") from exc
                await asyncio.sleep(random.uniform(0.05, 0.2))
        if not rows:
            return None
        return PlatformAuthProbe(*rows[0])

    async def save_platform_auth_probe(self, probe: PlatformAuthProbe) -> None:
        """Persist a non-secret active-probe result."""

        await self.init()

        async def write(db: aiosqlite.Connection) -> None:
            await db.execute(
                """
                INSERT INTO platform_auth_probes(
                    platform, fingerprint, status, credential_source, probed_at_mono, probed_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, fingerprint) DO UPDATE SET
                    status=excluded.status,
                    credential_source=excluded.credential_source,
                    probed_at_mono=excluded.probed_at_mono,
                    probed_at_utc=excluded.probed_at_utc
                """,
                (
                    probe.platform,
                    probe.fingerprint,
                    probe.status,
                    probe.credential_source,
                    probe.probed_at_mono,
                    probe.probed_at_utc,
                ),
            )

        await self._immediate_write(write)
        probe_cache_mono_keys.add(probe_cache_key(probe.platform, probe.fingerprint))

    async def delete_platform_auth_probe(self, *, platform: str, fingerprint: str) -> None:
        await self.init()

        async def delete(db: aiosqlite.Connection) -> None:
            await db.execute(
                "DELETE FROM platform_auth_probes WHERE platform=? AND fingerprint=?",
                (platform, fingerprint),
            )

        await self._immediate_write(delete)
        probe_cache_mono_keys.discard(probe_cache_key(platform, fingerprint))

    async def invalidate_platform_auth_probes(self, *, platform: str) -> None:
        """Discard every cached readiness result for a platform."""

        await self.init()

        async def delete(db: aiosqlite.Connection) -> None:
            await db.execute("DELETE FROM platform_auth_probes WHERE platform=?", (platform,))

        await self._immediate_write(delete)
        probe_cache_mono_keys.difference_update(
            key for key in probe_cache_mono_keys if key[0] == platform
        )

    @staticmethod
    def logical_query_key(*, session_id: str, topic_id: str, canonical_original_prompt: str) -> str:
        raw = "\0".join((session_id, topic_id, canonical_original_prompt))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def seed_auth_recovery_anchor(
        self,
        *,
        session_id: str,
        topic_id: str,
        canonical_original_prompt: str,
    ) -> str:
        """Persist the first auth_required prompt for later recovery claims."""

        await self.init()
        key = self.logical_query_key(
            session_id=session_id,
            topic_id=topic_id,
            canonical_original_prompt=canonical_original_prompt,
        )
        prompt_hash = hashlib.sha256(canonical_original_prompt.encode("utf-8")).hexdigest()
        now = datetime.now(tz=UTC)
        expires_at = now + timedelta(hours=get_settings().auth_recovery_attempt_ttl_hours)

        async def seed(db: aiosqlite.Connection) -> str:
            rows = list(
                await db.execute_fetchall(
                    """
                    SELECT canonical_original_prompt, updated_at_utc, expires_at_utc
                    FROM auth_recovery_attempts WHERE logical_query_key=?
                    """,
                    (key,),
                )
            )
            if rows:
                stored_prompt, updated_at_raw, expires_at_raw = rows[0]
                if self._auth_recovery_row_is_fresh(
                    updated_at_raw=updated_at_raw,
                    expires_at_raw=expires_at_raw,
                    now=now,
                ):
                    return str(stored_prompt)
                await db.execute(
                    "DELETE FROM auth_recovery_attempts WHERE logical_query_key=?", (key,)
                )
            await db.execute(
                """
                INSERT INTO auth_recovery_attempts(
                    logical_query_key, attempt, session_id, topic_id, prompt_hash,
                    canonical_original_prompt, updated_at_utc, expires_at_utc
                ) VALUES (?, 0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    session_id,
                    topic_id,
                    prompt_hash,
                    canonical_original_prompt,
                    now.isoformat(),
                    expires_at.isoformat(),
                ),
            )
            return canonical_original_prompt

        return await self._immediate_write(seed)

    async def resolve_auth_recovery_prompt(
        self,
        *,
        session_id: str,
        topic_id: str,
    ) -> str | None:
        """Return the anchored original prompt for an open recovery chain."""

        await self.init()

        async with self.connect() as db:
            row = await self._latest_auth_recovery_row(db, session_id=session_id, topic_id=topic_id)
            if row is None:
                return None
            return str(row["canonical_original_prompt"])

    async def _latest_auth_recovery_row(
        self,
        db: aiosqlite.Connection,
        *,
        session_id: str,
        topic_id: str,
    ) -> dict[str, Any] | None:
        rows = list(
            await db.execute_fetchall(
                """
                SELECT logical_query_key, attempt, canonical_original_prompt,
                    updated_at_utc, expires_at_utc
                FROM auth_recovery_attempts
                WHERE session_id=? AND topic_id=?
                ORDER BY updated_at_utc DESC
                LIMIT 1
                """,
                (session_id, topic_id),
            )
        )
        if not rows:
            return None
        key, attempt, prompt, updated_at_raw, expires_at_raw = rows[0]
        now = datetime.now(tz=UTC)
        if not self._auth_recovery_row_is_fresh(
            updated_at_raw=updated_at_raw,
            expires_at_raw=expires_at_raw,
            now=now,
        ):
            return None
        return {
            "logical_query_key": str(key),
            "attempt": int(attempt),
            "canonical_original_prompt": str(prompt),
        }

    @staticmethod
    def _auth_recovery_row_is_fresh(
        *,
        updated_at_raw: object,
        expires_at_raw: object,
        now: datetime,
    ) -> bool:
        try:
            updated_at = datetime.fromisoformat(str(updated_at_raw))
            if updated_at.tzinfo is None:
                return False
            age = now - updated_at.astimezone(UTC)
            if age.total_seconds() < 0 or age > timedelta(
                hours=get_settings().auth_recovery_attempt_ttl_hours
            ):
                return False
            if expires_at_raw:
                expires_at = datetime.fromisoformat(str(expires_at_raw))
                if expires_at.tzinfo is None or now > expires_at.astimezone(UTC):
                    return False
        except (TypeError, ValueError):
            return False
        return True

    async def claim_auth_recovery_attempt(
        self,
        *,
        session_id: str,
        topic_id: str,
        canonical_original_prompt: str,
    ) -> AuthRecoveryAttemptClaim:
        """Atomically claim one of at most two post-auth automatic retries."""

        await self.init()
        anchored = await self.resolve_auth_recovery_prompt(
            session_id=session_id, topic_id=topic_id
        )
        prompt = anchored or canonical_original_prompt
        key = self.logical_query_key(
            session_id=session_id,
            topic_id=topic_id,
            canonical_original_prompt=prompt,
        )
        prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        now = datetime.now(tz=UTC)
        expires_at = now + timedelta(hours=get_settings().auth_recovery_attempt_ttl_hours)

        async def claim(db: aiosqlite.Connection) -> AuthRecoveryAttemptClaim:
            rows = list(
                await db.execute_fetchall(
                    """
                    SELECT attempt, canonical_original_prompt, updated_at_utc, expires_at_utc
                    FROM auth_recovery_attempts WHERE logical_query_key=?
                    """,
                    (key,),
                )
            )
            if rows:
                attempt, stored_prompt, updated_at_raw, expires_at_raw = rows[0]
                if not self._auth_recovery_row_is_fresh(
                    updated_at_raw=updated_at_raw,
                    expires_at_raw=expires_at_raw,
                    now=now,
                ):
                    await db.execute(
                        "DELETE FROM auth_recovery_attempts WHERE logical_query_key=?", (key,)
                    )
                    rows = []
                else:
                    stored_attempt = int(attempt)
                    # attempt 0 = anchored at auth_required; 1/2 = automatic re-dispatches
                    if stored_attempt >= 2:
                        return AuthRecoveryAttemptClaim(
                            logical_query_key=key,
                            attempt=stored_attempt,
                            canonical_original_prompt=str(stored_prompt),
                            allowed=False,
                            error_code="auth_retry_exhausted",
                        )
                    next_attempt = stored_attempt + 1
                    await db.execute(
                        """
                        UPDATE auth_recovery_attempts
                        SET attempt=?, updated_at_utc=?, expires_at_utc=?
                        WHERE logical_query_key=?
                        """,
                        (next_attempt, now.isoformat(), expires_at.isoformat(), key),
                    )
                    return AuthRecoveryAttemptClaim(
                        logical_query_key=key,
                        attempt=next_attempt,
                        canonical_original_prompt=str(stored_prompt),
                        allowed=True,
                    )
            await db.execute(
                """
                INSERT INTO auth_recovery_attempts(
                    logical_query_key, attempt, session_id, topic_id, prompt_hash,
                    canonical_original_prompt, updated_at_utc, expires_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    1,
                    session_id,
                    topic_id,
                    prompt_hash,
                    prompt,
                    now.isoformat(),
                    expires_at.isoformat(),
                ),
            )
            return AuthRecoveryAttemptClaim(
                logical_query_key=key,
                attempt=1,
                canonical_original_prompt=prompt,
                allowed=True,
            )

        return await self._immediate_write(claim)

    @staticmethod
    async def _require_topic_owner(
        db: aiosqlite.Connection,
        *,
        session_id: str,
        topic_id: str,
    ) -> None:
        rows = await db.execute_fetchall(
            "SELECT session_id FROM topics WHERE id=?",
            (topic_id,),
        )
        if not rows or str(rows[0][0]) != session_id:
            raise ValueError(f"topic {topic_id!r} does not belong to session {session_id!r}")

    async def ensure_topic(
        self,
        *,
        session_id: str,
        query: str,
        topic_id: str | None = None,
    ) -> TopicHandle:
        await self.init()
        now = _now_iso()
        title = _short_title(query)
        resolved_topic_id = topic_id or _stable_id("topic", session_id, title)
        async with self.connect() as db:
            existing = await db.execute_fetchall(
                "SELECT session_id FROM topics WHERE id=?",
                (resolved_topic_id,),
            )
            if existing and str(existing[0][0]) != session_id:
                raise ValueError(
                    f"topic {resolved_topic_id!r} does not belong to session {session_id!r}"
                )
            await db.execute(
                """
                INSERT INTO sessions(id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at
                """,
                (session_id, title, now, now),
            )
            await db.execute(
                """
                INSERT INTO topics(id, session_id, title, current_intent, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    current_intent=excluded.current_intent,
                    updated_at=excluded.updated_at
                """,
                (resolved_topic_id, session_id, title, query, now, now),
            )
            await db.commit()
        return TopicHandle(id=resolved_topic_id, session_id=session_id, title=title)

    async def record_control_exchange(
        self,
        *,
        session_id: str,
        source_turn_id: str,
        user_content: str,
        assistant_content: str,
    ) -> TopicHandle:
        """Persist non-research guidance without creating research artifacts."""

        await self.init()
        user_at = datetime.now(tz=UTC)
        assistant_at = user_at + timedelta(microseconds=1)
        topic_id = _stable_id("control-topic", session_id)
        title = "产品使用与意图澄清"
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            await db.execute(
                """
                INSERT INTO sessions(id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at
                """,
                (session_id, _short_title(user_content), user_at.isoformat(), assistant_at.isoformat()),
            )
            await db.execute(
                """
                INSERT INTO topics(id, session_id, title, current_intent, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at
                """,
                (
                    topic_id,
                    session_id,
                    title,
                    CONTROL_TOPIC_INTENT,
                    user_at.isoformat(),
                    assistant_at.isoformat(),
                ),
            )
            await db.executemany(
                """
                INSERT OR IGNORE INTO messages(
                    id, session_id, topic_id, role, content, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        _stable_id("control-message", session_id, source_turn_id, "user"),
                        session_id,
                        topic_id,
                        "user",
                        user_content,
                        user_at.isoformat(),
                    ),
                    (
                        _stable_id("control-message", session_id, source_turn_id, "assistant"),
                        session_id,
                        topic_id,
                        "assistant",
                        assistant_content,
                        assistant_at.isoformat(),
                    ),
                ),
            )
            await db.commit()
        return TopicHandle(id=topic_id, session_id=session_id, title=title)

    async def record_message(
        self,
        *,
        session_id: str,
        topic_id: str,
        role: str,
        content: str,
    ) -> None:
        now = _now_iso()
        message_id = _stable_id("message", session_id, topic_id, role, now, content)
        async with self.connect() as db:
            await self._require_topic_owner(db, session_id=session_id, topic_id=topic_id)
            await db.execute(
                """
                INSERT OR IGNORE INTO messages(id, session_id, topic_id, role, content, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (message_id, session_id, topic_id, role, content, now),
            )
            await db.commit()

    async def create_run(
        self,
        *,
        session_id: str,
        topic_id: str,
        query: str,
        platforms: list[str],
        mode: str,
        run_id: str | None = None,
    ) -> str:
        now = _now_iso()
        run_id = run_id or _stable_id("run", session_id, topic_id, now, query)
        platforms_json = _json_dumps(platforms)
        expected = (session_id, topic_id, query, mode, platforms_json)
        async with self.connect() as db:
            await self._require_topic_owner(db, session_id=session_id, topic_id=topic_id)
            await db.execute(
                """
                INSERT OR IGNORE INTO runs(
                    id, session_id, topic_id, query, mode, platforms_json,
                    status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, *expected, "running", now),
            )
            rows = await db.execute_fetchall(
                """
                SELECT session_id, topic_id, query, mode, platforms_json
                FROM runs WHERE id=?
                """,
                (run_id,),
            )
            await db.commit()
        if not rows or tuple(rows[0]) != expected:
            raise ValueError(f"run_id {run_id!r} is already bound to different inputs")
        return run_id

    async def save_plan(self, *, run_id: str, plan: SearchPlan | None) -> None:
        if plan is None:
            return
        async with self.connect() as db:
            await db.execute(
                "UPDATE runs SET plan_json=? WHERE id=?",
                (_json_dumps(plan.model_dump(mode="json")), run_id),
            )
            await db.commit()

    async def save_corpus(
        self,
        *,
        session_id: str,
        topic_id: str,
        run_id: str,
        raw_corpus: RawCorpus | None,
        filtered_corpus: FilteredCorpus | None,
        web_corpus: WebCorpus | None,
    ) -> int:
        corpus = filtered_corpus
        if corpus is None and raw_corpus is not None:
            posts = raw_corpus.posts
            comments = raw_corpus.comments
        elif corpus is not None:
            posts = corpus.posts
            comments = corpus.comments
        else:
            posts = []
            comments = []

        rows: list[tuple[Any, ...]] = []
        observed_at = _now_iso()

        def retained_excerpt(value: str) -> str:
            if self.retention == "metadata":
                return ""
            return _excerpt(value, self.max_excerpt_chars)

        for post in posts:
            content_hash = hashlib.sha256(post.content.encode("utf-8")).hexdigest()
            evidence_id = _stable_id("post", topic_id, post.platform.value, post.post_id)
            rows.append(
                (
                    evidence_id,
                    session_id,
                    topic_id,
                    run_id,
                    "post",
                    post.platform.value,
                    post.post_id,
                    None,
                    post.url,
                    post.author_pseudonym,
                    retained_excerpt(post.content or post.title),
                    content_hash,
                    post.upvotes,
                    post.created_at.isoformat() if post.created_at else None,
                    observed_at,
                    _json_dumps({"comment_count": post.comment_count, "images": post.images[:3]}),
                )
            )
        for comment in comments:
            content_hash = hashlib.sha256(comment.content.encode("utf-8")).hexdigest()
            evidence_id = _stable_id("comment", topic_id, comment.platform.value, comment.comment_id)
            rows.append(
                (
                    evidence_id,
                    session_id,
                    topic_id,
                    run_id,
                    "comment",
                    comment.platform.value,
                    comment.comment_id,
                    comment.parent_post_id,
                    "",
                    comment.author_pseudonym,
                    retained_excerpt(comment.content),
                    content_hash,
                    comment.upvotes,
                    comment.created_at.isoformat() if comment.created_at else None,
                    observed_at,
                    _json_dumps({"parent_comment_id": comment.parent_comment_id}),
                )
            )

        if web_corpus is not None:
            for doc in web_corpus.documents:
                content_hash = hashlib.sha256(doc.content.encode("utf-8")).hexdigest()
                evidence_id = _stable_id("web", topic_id, doc.url)
                rows.append(
                    (
                        evidence_id,
                        session_id,
                        topic_id,
                        run_id,
                        "web",
                        "web",
                        doc.url,
                        None,
                        doc.url,
                        doc.source_name,
                        retained_excerpt(doc.content or doc.snippet),
                        content_hash,
                        None,
                        doc.published_at.isoformat() if doc.published_at else None,
                        observed_at,
                        _json_dumps(
                            {
                                "title": doc.title,
                                "source_type": doc.source_type.value,
                                "trust_score": doc.trust_score,
                            }
                        ),
                    )
                )

        if not rows:
            return 0

        async with self.connect() as db:
            await self._require_topic_owner(db, session_id=session_id, topic_id=topic_id)
            await db.executemany(
                """
                INSERT OR REPLACE INTO evidence_items(
                    id, session_id, topic_id, run_id, item_type, platform, source_id,
                    parent_source_id, url, author_pseudonym, excerpt, content_hash,
                    upvotes, source_created_at, observed_at, metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            await db.commit()
        return len(rows)

    async def complete_run(
        self,
        *,
        run_id: str,
        report: Report | dict[str, Any] | None,
        audit: dict[str, Any] | None = None,
        status: str = "completed",
    ) -> None:
        report_json = None
        if isinstance(report, Report):
            report_json = _json_dumps(report.model_dump(mode="json"))
        elif report is not None:
            report_json = _json_dumps(report)
        async with self.connect() as db:
            await db.execute(
                """
                UPDATE runs
                SET status=?, report_json=?, audit_json=?, completed_at=?
                WHERE id=?
                """,
                (status, report_json, _json_dumps(audit or {}), _now_iso(), run_id),
            )
            await db.commit()

    async def build_context(
        self,
        *,
        session_id: str,
        topic_id: str,
        limit: int = 12,
    ) -> WorkspaceContext:
        async with self.connect() as db:
            await self._require_topic_owner(db, session_id=session_id, topic_id=topic_id)
            evidence_rows = await db.execute_fetchall(
                """
                SELECT item_type, platform, author_pseudonym, excerpt, url, observed_at
                FROM evidence_items
                WHERE session_id=? AND topic_id=? AND excerpt != ''
                ORDER BY observed_at DESC
                LIMIT ?
                """,
                (session_id, topic_id, limit),
            )
            report_rows = await db.execute_fetchall(
                """
                SELECT report_json
                FROM runs
                WHERE session_id=? AND topic_id=? AND report_json IS NOT NULL
                ORDER BY completed_at DESC
                LIMIT 3
                """,
                (session_id, topic_id),
            )

        lines: list[str] = []
        for raw_report, in report_rows:
            try:
                report = json.loads(raw_report)
            except json.JSONDecodeError:
                continue
            title = report.get("title") or "Untitled report"
            summary = report.get("summary") or ""
            lines.append(f"[PRIOR_REPORT] {title}: {_excerpt(summary, 220)}")

        for item_type, platform, author, excerpt, url, _observed_at in evidence_rows:
            label = f"{item_type}:{platform}"
            who = author or "unknown"
            suffix = f" ({url})" if url else ""
            lines.append(f"[PRIOR_EVIDENCE:{label}] {who}: {excerpt}{suffix}")

        return WorkspaceContext(
            topic_id=topic_id,
            summary="\n".join(lines),
            evidence_count=len(evidence_rows),
            report_count=len(report_rows),
        )

    async def list_sessions(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Return session summaries for the sidebar history rail, newest first."""

        await self.init()
        async with self.connect() as db:
            rows = await db.execute_fetchall(
                """
                SELECT
                    s.id,
                    s.title,
                    s.created_at,
                    s.updated_at,
                    (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id),
                    (
                        SELECT content FROM messages m
                        WHERE m.session_id = s.id AND m.role = 'user'
                        ORDER BY m.created_at ASC LIMIT 1
                    ),
                    (
                        SELECT m.topic_id FROM messages m
                        JOIN topics t ON t.id = m.topic_id
                        WHERE m.session_id = s.id
                          AND t.current_intent != ?
                        ORDER BY m.created_at DESC LIMIT 1
                    )
                FROM sessions s
                ORDER BY s.updated_at DESC
                LIMIT ?
                """,
                (CONTROL_TOPIC_INTENT, limit),
            )

        sessions: list[dict[str, Any]] = []
        for session_id, title, created_at, updated_at, message_count, first_user, topic_id in rows:
            if not message_count:
                continue
            sessions.append(
                {
                    "session_id": session_id,
                    "title": (title or first_user or "未命名避雷主题").strip()[:60],
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "message_count": message_count,
                    "topic_id": topic_id,
                }
            )
        return sessions

    async def get_session_detail(self, session_id: str) -> dict[str, Any] | None:
        """Return the ordered message transcript for one session, or None."""

        await self.init()
        async with self.connect() as db:
            session_rows = await db.execute_fetchall(
                """
                SELECT id, title, created_at, updated_at, conversation_json
                FROM sessions WHERE id = ?
                """,
                (session_id,),
            )
            if not session_rows:
                return None
            message_rows = await db.execute_fetchall(
                """
                SELECT role, content, created_at, topic_id
                FROM messages
                WHERE session_id = ?
                ORDER BY created_at ASC
                """,
                (session_id,),
            )
            topic_rows = await db.execute_fetchall(
                """
                SELECT id FROM topics
                WHERE session_id=? AND current_intent != ?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (session_id, CONTROL_TOPIC_INTENT),
            )

        _sid, title, created_at, updated_at, conversation_json = session_rows[0]
        messages = [
            {
                "role": role,
                "content": content,
                "created_at": created_at,
                "topic_id": topic_id,
            }
            for role, content, created_at, topic_id in message_rows
        ]
        topic_id = str(topic_rows[0][0]) if topic_rows else None
        conversation: dict[str, Any] | None = None
        if conversation_json:
            try:
                parsed = json.loads(str(conversation_json))
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict) and "mapping" in parsed:
                conversation = parsed
        return {
            "session_id": session_id,
            "title": title,
            "created_at": created_at,
            "updated_at": updated_at,
            "topic_id": topic_id,
            "messages": messages,
            "conversation": conversation,
        }

    async def save_session_conversation(
        self, session_id: str, conversation: dict[str, Any]
    ) -> bool:
        """Persist the ChatGPT-style conversation tree for one session."""

        await self.init()
        if not isinstance(conversation.get("mapping"), dict):
            return False
        payload = json.dumps(
            {
                "mapping": conversation.get("mapping") or {},
                "current_node": conversation.get("current_node"),
            },
            ensure_ascii=False,
        )
        async with self.connect() as db:
            cursor = await db.execute(
                """
                UPDATE sessions
                SET conversation_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (payload, _now_iso(), session_id),
            )
            await db.commit()
            return cursor.rowcount > 0

    async def delete_session(self, session_id: str) -> list[str] | None:
        """Delete a session and return topic ids for vector-memory cleanup."""

        await self.init()
        async with self.connect() as db:
            session_rows = await db.execute_fetchall(
                "SELECT id FROM sessions WHERE id = ?",
                (session_id,),
            )
            if not session_rows:
                return None
            topic_rows = await db.execute_fetchall(
                "SELECT id FROM topics WHERE session_id = ?",
                (session_id,),
            )
            topic_ids = [str(row[0]) for row in topic_rows]
            await db.execute("BEGIN")
            await db.execute("DELETE FROM evidence_items WHERE session_id = ?", (session_id,))
            await db.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            await db.execute("DELETE FROM runs WHERE session_id = ?", (session_id,))
            await db.execute("DELETE FROM topics WHERE session_id = ?", (session_id,))
            await db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            await db.commit()
        return topic_ids

    async def rename_session(self, session_id: str, title: str) -> bool:
        """Rename a session; returns False when the session does not exist."""

        await self.init()
        async with self.connect() as db:
            cursor = await db.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (title.strip()[:60], _now_iso(), session_id),
            )
            await db.commit()
            return cursor.rowcount > 0

    async def list_evidence_chunks(
        self,
        *,
        session_id: str,
        topic_id: str,
        run_id: str | None = None,
        limit: int = 200,
    ) -> list[EvidenceChunk]:
        """Return stored evidence excerpts as typed chunks for semantic indexing."""

        await self.init()
        where = "session_id=? AND topic_id=? AND excerpt != ''"
        params: list[Any] = [session_id, topic_id]
        if run_id:
            where += " AND run_id=?"
            params.append(run_id)
        params.append(limit)

        async with self.connect() as db:
            await self._require_topic_owner(db, session_id=session_id, topic_id=topic_id)
            rows = await db.execute_fetchall(
                f"""
                SELECT
                    id, session_id, topic_id, run_id, item_type, platform, url,
                    author_pseudonym, excerpt, observed_at, metadata_json
                FROM evidence_items
                WHERE {where}
                ORDER BY observed_at DESC
                LIMIT ?
                """,
                tuple(params),
            )

        chunks: list[EvidenceChunk] = []
        for (
            evidence_id,
            session_id,
            row_topic_id,
            row_run_id,
            item_type,
            platform,
            url,
            author,
            excerpt,
            observed_at,
            metadata_raw,
        ) in rows:
            metadata = _loads_object(metadata_raw)
            source_type = "official_web" if item_type == "web_document" else "ugc"
            trust_score = float(metadata.get("trust_score", 0.5) or 0.5)
            chunks.append(
                EvidenceChunk(
                    chunk_id=evidence_id,
                    text=excerpt,
                    source_type=source_type,
                    platform=platform,
                    url=url,
                    author_pseudonym=author,
                    title=str(metadata.get("title") or ""),
                    session_id=session_id,
                    topic_id=row_topic_id,
                    run_id=row_run_id,
                    trust_score=trust_score,
                    observed_at=_parse_dt(observed_at),
                    metadata=metadata,
                )
            )
        return chunks


def _loads_object(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None
