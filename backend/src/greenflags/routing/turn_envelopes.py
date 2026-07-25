"""Durable, canonical identity for accepted chat turns."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from greenflags.storage.research_workspace import ResearchWorkspaceStore

TURN_FINGERPRINT_SCHEMA = "turn-fp-v1"
_ALLOWED_PLATFORMS = frozenset({"xhs", "zhihu", "tieba", "weibo"})


@dataclass(frozen=True)
class TurnDefaults:
    platforms: tuple[str, ...]
    max_iterations: int
    deep_mode: bool


@dataclass(frozen=True)
class TurnEnvelope:
    origin_session_id: str
    source_turn_id: str
    raw_query: str
    canonical_payload: dict[str, Any]
    canonical_json: str
    fingerprint: str
    received_at: str
    version: str = TURN_FINGERPRINT_SCHEMA


@dataclass(frozen=True)
class EnvelopeClaim:
    envelope: TurnEnvelope
    created: bool = False
    replayed: bool = False
    conflict: bool = False
    terminal_status: str | None = None
    terminal_events: tuple[str, ...] = ()


def canonicalize_turn_payload(
    payload: dict[str, Any],
    *,
    defaults: TurnDefaults,
    persisted: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str, str]:
    """Return the frozen turn-fp-v1 payload, JSON encoding, and digest."""

    options = payload.get("options") or {}
    query = unicodedata.normalize("NFC", str(payload.get("query", ""))).strip()
    origin_session_id = str(payload.get("session_id", "")).strip()
    origin_topic_id = _optional_text(options.get("topic_id"))
    reply_to_correlation_id = _optional_text(payload.get("reply_to_correlation_id"))

    supplied_platforms = options.get("platforms")
    platforms = _normalize_platforms(supplied_platforms)
    if not platforms:
        platforms = list(
            persisted.get("platforms", defaults.platforms)
            if persisted is not None
            else defaults.platforms
        )

    max_iterations = options.get("max_iterations")
    if max_iterations is None:
        max_iterations = (
            persisted.get("max_iterations", defaults.max_iterations)
            if persisted is not None
            else defaults.max_iterations
        )

    deep_mode = options.get("deep_mode")
    if deep_mode is None:
        deep_mode = (
            persisted.get("deep_mode", defaults.deep_mode)
            if persisted is not None
            else defaults.deep_mode
        )

    approval = _canonical_approval(options.get("approval"))
    canonical = {
        "schema": TURN_FINGERPRINT_SCHEMA,
        "query": query,
        "origin_session_id": origin_session_id,
        "origin_topic_id": origin_topic_id,
        "reply_to_correlation_id": reply_to_correlation_id,
        "platforms": platforms,
        "max_iterations": max_iterations,
        "deep_mode": deep_mode,
        "approval": approval,
    }
    encoded = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return canonical, encoded, fingerprint


class TurnEnvelopeRepository:
    """Claim immutable turn identity before any routing side effect."""

    def __init__(self, workspace: ResearchWorkspaceStore) -> None:
        self.workspace = workspace

    async def init(self) -> None:
        await self.workspace.init()
        async with self.workspace.connect() as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS turn_envelopes (
                    origin_session_id TEXT NOT NULL,
                    source_turn_id TEXT NOT NULL,
                    raw_query TEXT NOT NULL,
                    canonical_payload_json TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    version TEXT NOT NULL,
                    terminal_status TEXT,
                    terminal_events_json TEXT,
                    PRIMARY KEY(origin_session_id, source_turn_id)
                )
                """
            )
            columns = {
                str(row[1])
                for row in await db.execute_fetchall("PRAGMA table_info(turn_envelopes)")
            }
            if "terminal_status" not in columns:
                await db.execute("ALTER TABLE turn_envelopes ADD COLUMN terminal_status TEXT")
            if "terminal_events_json" not in columns:
                await db.execute(
                    "ALTER TABLE turn_envelopes ADD COLUMN terminal_events_json TEXT"
                )
            await db.commit()

    async def claim(
        self,
        payload: dict[str, Any],
        *,
        defaults: TurnDefaults,
    ) -> EnvelopeClaim:
        await self.init()
        origin_session_id = str(payload.get("session_id", "")).strip()
        source_turn_id = str(payload.get("source_turn_id", "")).strip()
        async with self.workspace.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            rows = await db.execute_fetchall(
                """
                SELECT raw_query, canonical_payload_json, fingerprint, received_at, version
                     , terminal_status, terminal_events_json
                FROM turn_envelopes
                WHERE origin_session_id=? AND source_turn_id=?
                """,
                (origin_session_id, source_turn_id),
            )
            if rows:
                (
                    raw_query,
                    stored_json,
                    stored_fingerprint,
                    received_at,
                    version,
                    terminal_status,
                    terminal_events_json,
                ) = rows[0]
                stored_payload = json.loads(stored_json)
                _canonical, _encoded, candidate_fingerprint = canonicalize_turn_payload(
                    payload,
                    defaults=defaults,
                    persisted=stored_payload,
                )
                await db.rollback()
                envelope = TurnEnvelope(
                    origin_session_id=origin_session_id,
                    source_turn_id=source_turn_id,
                    raw_query=str(raw_query),
                    canonical_payload=stored_payload,
                    canonical_json=str(stored_json),
                    fingerprint=str(stored_fingerprint),
                    received_at=str(received_at),
                    version=str(version),
                )
                if candidate_fingerprint == stored_fingerprint:
                    terminal_events = (
                        tuple(json.loads(terminal_events_json))
                        if terminal_events_json
                        else ()
                    )
                    return EnvelopeClaim(
                        envelope=envelope,
                        replayed=True,
                        terminal_status=str(terminal_status) if terminal_status else None,
                        terminal_events=terminal_events,
                    )
                return EnvelopeClaim(envelope=envelope, conflict=True)

            canonical, encoded, fingerprint = canonicalize_turn_payload(
                payload,
                defaults=defaults,
            )
            received_at = datetime.now(tz=UTC).isoformat()
            await db.execute(
                """
                INSERT INTO turn_envelopes(
                    origin_session_id, source_turn_id, raw_query,
                    canonical_payload_json, fingerprint, received_at, version
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    origin_session_id,
                    source_turn_id,
                    str(payload.get("query", "")),
                    encoded,
                    fingerprint,
                    received_at,
                    TURN_FINGERPRINT_SCHEMA,
                ),
            )
            await db.commit()
        return EnvelopeClaim(
            envelope=TurnEnvelope(
                origin_session_id=origin_session_id,
                source_turn_id=source_turn_id,
                raw_query=str(payload.get("query", "")),
                canonical_payload=canonical,
                canonical_json=encoded,
                fingerprint=fingerprint,
                received_at=received_at,
            ),
            created=True,
        )

    async def complete(
        self,
        envelope: TurnEnvelope,
        *,
        status: str,
        events: list[str],
    ) -> None:
        """Persist the exact terminal SSE event snapshot for safe reconnect replay."""

        if not events:
            raise ValueError("terminal turn snapshot must contain at least one event")
        async with self.workspace.connect() as db:
            cursor = await db.execute(
                """
                UPDATE turn_envelopes
                SET terminal_status=?, terminal_events_json=?
                WHERE origin_session_id=? AND source_turn_id=? AND fingerprint=?
                """,
                (
                    status,
                    json.dumps(events, ensure_ascii=False, separators=(",", ":")),
                    envelope.origin_session_id,
                    envelope.source_turn_id,
                    envelope.fingerprint,
                ),
            )
            await db.commit()
        if cursor.rowcount != 1:
            raise RuntimeError("turn envelope disappeared before terminal snapshot persistence")


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_platforms(value: object) -> list[str]:
    if value is None:
        return []
    platforms = sorted(
        {
            str(platform).strip().lower()
            for platform in value
            if str(platform).strip()
        }
    )
    invalid = set(platforms) - _ALLOWED_PLATFORMS
    if invalid:
        raise ValueError(f"unsupported platforms: {sorted(invalid)}")
    return platforms


def _canonical_approval(value: object) -> dict[str, str] | None:
    if value is None:
        return None
    approval = dict(value)
    decision = approval.get("decision")
    if hasattr(decision, "value"):
        decision = decision.value
    return {
        "approval_id": str(approval.get("approval_id", "")).strip(),
        "decision": str(decision).strip(),
    }
