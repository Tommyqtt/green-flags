"""Durable clarification correlations stored in the research workspace DB."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

import aiosqlite

from greenflags.storage.research_workspace import ResearchWorkspaceStore

CONTROL_SCOPE = "__control__"
CLARIFICATION_TTL = timedelta(minutes=30)


class CorrelationKind(StrEnum):
    CLARIFICATION = "clarification"
    RESEARCH_OFFER = "research_offer"


class CorrelationStatus(StrEnum):
    OPEN = "open"
    CONSUMED = "consumed"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"


class ConsumeOutcome(StrEnum):
    CONSUMED = "consumed"
    ALREADY_CONSUMED = "already_consumed"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    OWNER_MISMATCH = "owner_mismatch"


@dataclass(frozen=True)
class ClarificationCorrelation:
    correlation_id: str
    kind: CorrelationKind
    session_id: str
    topic_scope: str
    topic_id: str | None
    source_turn_id: str
    expected_slots: tuple[str, ...]
    question: str
    status: CorrelationStatus
    version: int
    created_at: datetime
    expires_at: datetime
    updated_at: datetime
    consumed_at: datetime | None = None
    superseded_by: str | None = None

    def sse_payload(self) -> dict[str, object]:
        return {
            "correlation_id": self.correlation_id,
            "correlation_kind": self.kind.value,
            "status": self.status.value,
            "expires_at": self.expires_at.isoformat(),
            "session_id": self.session_id,
            "topic_id": self.topic_id,
            "topic_scope": self.topic_scope,
            "expected_slots": list(self.expected_slots),
            "message": self.question,
        }


@dataclass(frozen=True)
class CorrelationAudit:
    correlation_id: str
    event_type: str
    from_status: CorrelationStatus | None
    to_status: CorrelationStatus
    version: int
    occurred_at: datetime


@dataclass(frozen=True)
class ConsumeResult:
    outcome: ConsumeOutcome
    correlation: ClarificationCorrelation | None

    def sse_payload(self, correlation_id: str) -> dict[str, object]:
        payload: dict[str, object] = {
            "correlation_id": correlation_id,
            "correlation_kind": (
                self.correlation.kind.value
                if self.correlation is not None
                else CorrelationKind.CLARIFICATION.value
            ),
            "status": self.outcome.value,
        }
        if self.correlation is not None:
            payload.update(
                {
                    "expires_at": self.correlation.expires_at.isoformat(),
                    "session_id": self.correlation.session_id,
                    "topic_id": self.correlation.topic_id,
                    "topic_scope": self.correlation.topic_scope,
                }
            )
        return payload


class ClarificationRepository:
    """Atomic SQLite state machine sharing the configured workspace file."""

    def __init__(
        self,
        workspace: ResearchWorkspaceStore,
        *,
        clock: Callable[[], datetime] | None = None,
        ttl: timedelta = CLARIFICATION_TTL,
    ) -> None:
        if ttl <= timedelta(0):
            raise ValueError("clarification ttl must be positive")
        self.workspace = workspace
        self.clock = clock or (lambda: datetime.now(tz=UTC))
        self.ttl = ttl

    async def init(self) -> None:
        await self.workspace.init()
        async with aiosqlite.connect(self.workspace.db_path) as db:
            await db.execute("PRAGMA foreign_keys=ON")
            await db.executescript(
                """
                CREATE TABLE IF NOT EXISTS routing_correlations (
                    correlation_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    topic_scope TEXT NOT NULL,
                    topic_id TEXT,
                    source_turn_id TEXT NOT NULL,
                    expected_slots_json TEXT NOT NULL,
                    question TEXT NOT NULL,
                    status TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    consumed_at TEXT,
                    superseded_by TEXT
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_routing_correlation_open_scope
                    ON routing_correlations(session_id, topic_scope, kind)
                    WHERE status = 'open';

                CREATE TABLE IF NOT EXISTS routing_correlation_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    correlation_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    from_status TEXT,
                    to_status TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    occurred_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(correlation_id) REFERENCES routing_correlations(correlation_id)
                );

                CREATE INDEX IF NOT EXISTS idx_routing_correlation_audit_id
                    ON routing_correlation_audit(correlation_id, audit_id);
                """
            )
            await db.commit()

    async def open(
        self,
        *,
        session_id: str,
        source_turn_id: str,
        question: str,
        expected_slots: tuple[str, ...] = ("subject",),
        kind: CorrelationKind = CorrelationKind.CLARIFICATION,
        topic_id: str | None = None,
    ) -> ClarificationCorrelation:
        await self.init()
        topic_scope = CONTROL_SCOPE if kind is CorrelationKind.CLARIFICATION else topic_id
        if not topic_scope:
            raise ValueError("research offer correlation requires topic_id")
        now = _ensure_utc(self.clock())
        correlation_id = secrets.token_urlsafe(24)
        expires_at = now + self.ttl
        async with aiosqlite.connect(self.workspace.db_path) as db:
            await db.execute("PRAGMA foreign_keys=ON")
            await db.execute("BEGIN IMMEDIATE")
            rows = await db.execute_fetchall(
                """
                SELECT correlation_id, version, expires_at
                FROM routing_correlations
                WHERE session_id=? AND topic_scope=? AND kind=? AND status='open'
                """,
                (session_id, topic_scope, kind.value),
            )
            for old_id, old_version, old_expires_at in rows:
                old_expired = _parse_datetime(old_expires_at) <= now
                new_status = (
                    CorrelationStatus.EXPIRED
                    if old_expired
                    else CorrelationStatus.SUPERSEDED
                )
                next_version = int(old_version) + 1
                await db.execute(
                    """
                    UPDATE routing_correlations
                    SET status=?, version=?, updated_at=?, superseded_by=?
                    WHERE correlation_id=? AND status='open' AND version=?
                    """,
                    (
                        new_status.value,
                        next_version,
                        now.isoformat(),
                        None if old_expired else correlation_id,
                        old_id,
                        old_version,
                    ),
                )
                await _append_audit(
                    db,
                    correlation_id=old_id,
                    event_type=new_status.value,
                    from_status=CorrelationStatus.OPEN,
                    to_status=new_status,
                    version=next_version,
                    now=now,
                    metadata={"superseded_by": correlation_id} if not old_expired else {},
                )

            await db.execute(
                """
                INSERT INTO routing_correlations(
                    correlation_id, kind, session_id, topic_scope, topic_id,
                    source_turn_id, expected_slots_json, question, status,
                    version, created_at, expires_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', 1, ?, ?, ?)
                """,
                (
                    correlation_id,
                    kind.value,
                    session_id,
                    topic_scope,
                    topic_id,
                    source_turn_id,
                    json.dumps(expected_slots, ensure_ascii=False),
                    question,
                    now.isoformat(),
                    expires_at.isoformat(),
                    now.isoformat(),
                ),
            )
            await _append_audit(
                db,
                correlation_id=correlation_id,
                event_type="opened",
                from_status=None,
                to_status=CorrelationStatus.OPEN,
                version=1,
                now=now,
            )
            await db.commit()
        correlation = await self.get(correlation_id)
        if correlation is None:  # pragma: no cover - transaction invariant
            raise RuntimeError("created clarification correlation disappeared")
        return correlation

    async def consume(
        self,
        correlation_id: str,
        *,
        session_id: str,
        topic_id: str | None = None,
    ) -> ConsumeResult:
        await self.init()
        now = _ensure_utc(self.clock())
        async with aiosqlite.connect(self.workspace.db_path) as db:
            await db.execute("PRAGMA foreign_keys=ON")
            await db.execute("BEGIN IMMEDIATE")
            row = await _fetch_row(db, correlation_id)
            if row is None:
                await db.rollback()
                return ConsumeResult(ConsumeOutcome.NOT_FOUND, None)
            correlation = _from_row(row)
            owner_mismatch = correlation.session_id != session_id
            if correlation.kind is CorrelationKind.CLARIFICATION:
                owner_mismatch = owner_mismatch or correlation.topic_scope != CONTROL_SCOPE
            else:
                owner_mismatch = owner_mismatch or correlation.topic_id != topic_id
            if owner_mismatch:
                await db.rollback()
                return ConsumeResult(ConsumeOutcome.OWNER_MISMATCH, None)
            if correlation.status is CorrelationStatus.CONSUMED:
                await db.rollback()
                return ConsumeResult(ConsumeOutcome.ALREADY_CONSUMED, correlation)
            if correlation.status is CorrelationStatus.SUPERSEDED:
                await db.rollback()
                return ConsumeResult(ConsumeOutcome.SUPERSEDED, correlation)
            if correlation.status is CorrelationStatus.EXPIRED:
                await db.rollback()
                return ConsumeResult(ConsumeOutcome.EXPIRED, correlation)
            if correlation.expires_at <= now:
                next_version = correlation.version + 1
                cursor = await db.execute(
                    """
                    UPDATE routing_correlations
                    SET status='expired', version=?, updated_at=?
                    WHERE correlation_id=? AND status='open' AND version=?
                    """,
                    (
                        next_version,
                        now.isoformat(),
                        correlation_id,
                        correlation.version,
                    ),
                )
                if cursor.rowcount == 1:
                    await _append_audit(
                        db,
                        correlation_id=correlation_id,
                        event_type="expired",
                        from_status=CorrelationStatus.OPEN,
                        to_status=CorrelationStatus.EXPIRED,
                        version=next_version,
                        now=now,
                    )
                    await db.commit()
                    reloaded = await self.get(correlation_id)
                    return ConsumeResult(ConsumeOutcome.EXPIRED, reloaded)

            next_version = correlation.version + 1
            cursor = await db.execute(
                """
                UPDATE routing_correlations
                SET status='consumed', version=?, updated_at=?, consumed_at=?
                WHERE correlation_id=? AND status='open' AND version=?
                """,
                (
                    next_version,
                    now.isoformat(),
                    now.isoformat(),
                    correlation_id,
                    correlation.version,
                ),
            )
            if cursor.rowcount == 1:
                await _append_audit(
                    db,
                    correlation_id=correlation_id,
                    event_type="consumed",
                    from_status=CorrelationStatus.OPEN,
                    to_status=CorrelationStatus.CONSUMED,
                    version=next_version,
                    now=now,
                )
                await db.commit()
                reloaded = await self.get(correlation_id)
                return ConsumeResult(ConsumeOutcome.CONSUMED, reloaded)

            await db.rollback()
        reloaded = await self.get(correlation_id)
        if reloaded is None:
            return ConsumeResult(ConsumeOutcome.NOT_FOUND, None)
        return ConsumeResult(_outcome_for_status(reloaded.status), reloaded)

    async def get(self, correlation_id: str) -> ClarificationCorrelation | None:
        await self.init()
        async with aiosqlite.connect(self.workspace.db_path) as db:
            row = await _fetch_row(db, correlation_id)
        return _from_row(row) if row is not None else None

    async def list_audit(self, correlation_id: str) -> list[CorrelationAudit]:
        await self.init()
        async with aiosqlite.connect(self.workspace.db_path) as db:
            rows = await db.execute_fetchall(
                """
                SELECT correlation_id, event_type, from_status, to_status,
                       version, occurred_at
                FROM routing_correlation_audit
                WHERE correlation_id=?
                ORDER BY audit_id
                """,
                (correlation_id,),
            )
        return [
            CorrelationAudit(
                correlation_id=row[0],
                event_type=row[1],
                from_status=CorrelationStatus(row[2]) if row[2] else None,
                to_status=CorrelationStatus(row[3]),
                version=int(row[4]),
                occurred_at=_parse_datetime(row[5]),
            )
            for row in rows
        ]


class ClarificationService:
    """Application service for the clarification-only G005 lifecycle."""

    def __init__(self, repository: ClarificationRepository) -> None:
        self.repository = repository

    async def open_clarification(
        self,
        *,
        session_id: str,
        source_turn_id: str,
        question: str,
    ) -> ClarificationCorrelation:
        return await self.repository.open(
            session_id=session_id,
            source_turn_id=source_turn_id,
            question=question,
        )

    async def open_research_offer(
        self,
        *,
        session_id: str,
        topic_id: str,
        source_turn_id: str,
        question: str,
    ) -> ClarificationCorrelation:
        return await self.repository.open(
            session_id=session_id,
            source_turn_id=source_turn_id,
            question=question,
            expected_slots=("research_confirmation",),
            kind=CorrelationKind.RESEARCH_OFFER,
            topic_id=topic_id,
        )

    async def consume(
        self,
        correlation_id: str,
        *,
        session_id: str,
        topic_id: str | None = None,
    ) -> ConsumeResult:
        return await self.repository.consume(
            correlation_id,
            session_id=session_id,
            topic_id=topic_id,
        )


def build_clarification_service() -> ClarificationService:
    return ClarificationService(ClarificationRepository(ResearchWorkspaceStore()))


async def _fetch_row(db: aiosqlite.Connection, correlation_id: str) -> tuple[object, ...] | None:
    rows = await db.execute_fetchall(
        """
        SELECT correlation_id, kind, session_id, topic_scope, topic_id,
               source_turn_id, expected_slots_json, question, status, version,
               created_at, expires_at, updated_at, consumed_at, superseded_by
        FROM routing_correlations
        WHERE correlation_id=?
        """,
        (correlation_id,),
    )
    return rows[0] if rows else None


def _from_row(row: tuple[object, ...]) -> ClarificationCorrelation:
    return ClarificationCorrelation(
        correlation_id=str(row[0]),
        kind=CorrelationKind(str(row[1])),
        session_id=str(row[2]),
        topic_scope=str(row[3]),
        topic_id=str(row[4]) if row[4] is not None else None,
        source_turn_id=str(row[5]),
        expected_slots=tuple(json.loads(str(row[6]))),
        question=str(row[7]),
        status=CorrelationStatus(str(row[8])),
        version=int(str(row[9])),
        created_at=_parse_datetime(str(row[10])),
        expires_at=_parse_datetime(str(row[11])),
        updated_at=_parse_datetime(str(row[12])),
        consumed_at=_parse_datetime(str(row[13])) if row[13] is not None else None,
        superseded_by=str(row[14]) if row[14] is not None else None,
    )


async def _append_audit(
    db: aiosqlite.Connection,
    *,
    correlation_id: str,
    event_type: str,
    from_status: CorrelationStatus | None,
    to_status: CorrelationStatus,
    version: int,
    now: datetime,
    metadata: dict[str, object] | None = None,
) -> None:
    await db.execute(
        """
        INSERT INTO routing_correlation_audit(
            correlation_id, event_type, from_status, to_status,
            version, occurred_at, metadata_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            correlation_id,
            event_type,
            from_status.value if from_status else None,
            to_status.value,
            version,
            now.isoformat(),
            json.dumps(metadata or {}, ensure_ascii=False, sort_keys=True),
        ),
    )


def _parse_datetime(value: str) -> datetime:
    return _ensure_utc(datetime.fromisoformat(value))


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("correlation clock must return timezone-aware datetime")
    return value.astimezone(UTC)


def _outcome_for_status(status: CorrelationStatus) -> ConsumeOutcome:
    return {
        CorrelationStatus.OPEN: ConsumeOutcome.NOT_FOUND,
        CorrelationStatus.CONSUMED: ConsumeOutcome.ALREADY_CONSUMED,
        CorrelationStatus.SUPERSEDED: ConsumeOutcome.SUPERSEDED,
        CorrelationStatus.EXPIRED: ConsumeOutcome.EXPIRED,
    }[status]
