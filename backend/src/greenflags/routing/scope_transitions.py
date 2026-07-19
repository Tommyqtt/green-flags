"""Durable two-phase new-session scope transitions."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

import aiosqlite

from greenflags.routing.models import (
    PolicyInput,
    ResolvedContext,
    RouteDecision,
    SemanticIntent,
    TopicRelation,
    TurnClassification,
)
from greenflags.routing.policy import RoutingPolicy
from greenflags.storage.research_workspace import ResearchWorkspaceStore


class TransitionStatus(StrEnum):
    PENDING = "pending"
    SCOPE_CREATED = "scope_created"
    SECOND_DECISION_PERSISTED = "second_decision_persisted"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True)
class ScopeTransition:
    transition_id: str
    origin_session_id: str
    source_turn_id: str
    payload_fingerprint: str
    subject: str
    old_topic_id: str | None
    new_session_id: str
    new_topic_id: str
    initial_decision_id: str
    status: TransitionStatus
    version: int
    second_decision_data: dict[str, object] | None
    error: str | None
    created_at: datetime
    updated_at: datetime

    @property
    def second_decision(self) -> RouteDecision | None:
        if self.second_decision_data is None:
            return None
        payload = dict(self.second_decision_data)
        payload.pop("decision_phase", None)
        payload.pop("transition_id", None)
        return RouteDecision.model_validate(payload)


@dataclass(frozen=True)
class BeginResult:
    transition: ScopeTransition
    created: bool
    conflict: bool


@dataclass(frozen=True)
class CasResult:
    transition: ScopeTransition
    updated: bool


@dataclass(frozen=True)
class ScopeExecution:
    transition: ScopeTransition
    second_decision: RouteDecision | None
    should_execute_second_action: bool
    replayed: bool = False
    conflict: bool = False
    cas_reloaded: bool = False


class ScopeTransitionRepository:
    def __init__(self, workspace: ResearchWorkspaceStore) -> None:
        self.workspace = workspace

    async def init(self) -> None:
        await self.workspace.init()
        async with aiosqlite.connect(self.workspace.db_path) as db:
            await db.executescript(
                """
                CREATE TABLE IF NOT EXISTS scope_transitions (
                    transition_id TEXT PRIMARY KEY,
                    origin_session_id TEXT NOT NULL,
                    source_turn_id TEXT NOT NULL,
                    payload_fingerprint TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    old_topic_id TEXT,
                    new_session_id TEXT NOT NULL,
                    new_topic_id TEXT NOT NULL,
                    initial_decision_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    second_decision_json TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(origin_session_id, source_turn_id)
                );

                CREATE TABLE IF NOT EXISTS scope_transition_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    transition_id TEXT NOT NULL,
                    from_status TEXT,
                    to_status TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    occurred_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(transition_id) REFERENCES scope_transitions(transition_id)
                );
                """
            )
            await db.commit()

    async def begin(
        self,
        *,
        origin_session_id: str,
        source_turn_id: str,
        query: str,
        subject: str,
        old_topic_id: str | None,
        initial_decision_id: str | None = None,
    ) -> BeginResult:
        await self.init()
        fingerprint = _fingerprint(query, subject, old_topic_id)
        now = _now()
        transition_id = secrets.token_urlsafe(18)
        new_session_id = f"session-{secrets.token_hex(12)}"
        new_topic_id = f"topic-{secrets.token_hex(12)}"
        initial_decision_id = initial_decision_id or _short_hash(
            f"initial:{origin_session_id}:{source_turn_id}:{fingerprint}"
        )
        async with aiosqlite.connect(self.workspace.db_path) as db:
            await db.execute("BEGIN IMMEDIATE")
            existing = await _fetch_identity(db, origin_session_id, source_turn_id)
            if existing is not None:
                await db.rollback()
                transition = _from_row(existing)
                return BeginResult(
                    transition,
                    created=False,
                    conflict=(
                        transition.payload_fingerprint != fingerprint
                        or transition.subject != subject
                    ),
                )
            await db.execute(
                """
                INSERT INTO scope_transitions(
                    transition_id, origin_session_id, source_turn_id,
                    payload_fingerprint, subject, old_topic_id, new_session_id,
                    new_topic_id, initial_decision_id, status, version,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 1, ?, ?)
                """,
                (
                    transition_id,
                    origin_session_id,
                    source_turn_id,
                    fingerprint,
                    subject,
                    old_topic_id,
                    new_session_id,
                    new_topic_id,
                    initial_decision_id,
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            await _audit(db, transition_id, None, TransitionStatus.PENDING, 1, now)
            await db.commit()
        transition = await self.get(transition_id)
        if transition is None:  # pragma: no cover
            raise RuntimeError("scope transition disappeared after insert")
        return BeginResult(transition, created=True, conflict=False)

    async def get(self, transition_id: str) -> ScopeTransition | None:
        await self.init()
        async with aiosqlite.connect(self.workspace.db_path) as db:
            row = await _fetch_id(db, transition_id)
        return _from_row(row) if row is not None else None

    async def cas_status(
        self,
        transition_id: str,
        *,
        expected_status: TransitionStatus,
        expected_version: int,
        new_status: TransitionStatus,
        second_decision_data: dict[str, object] | None = None,
        error: str | None = None,
    ) -> CasResult:
        now = _now()
        next_version = expected_version + 1
        async with aiosqlite.connect(self.workspace.db_path) as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                """
                UPDATE scope_transitions
                SET status=?, version=?, second_decision_json=COALESCE(?, second_decision_json),
                    error=COALESCE(?, error), updated_at=?
                WHERE transition_id=? AND status=? AND version=?
                """,
                (
                    new_status.value,
                    next_version,
                    json.dumps(second_decision_data, ensure_ascii=False, sort_keys=True)
                    if second_decision_data is not None
                    else None,
                    error,
                    now.isoformat(),
                    transition_id,
                    expected_status.value,
                    expected_version,
                ),
            )
            if cursor.rowcount == 1:
                await _audit(
                    db,
                    transition_id,
                    expected_status,
                    new_status,
                    next_version,
                    now,
                )
                await db.commit()
            else:
                await db.rollback()
        reloaded = await self.get(transition_id)
        if reloaded is None:
            raise KeyError(transition_id)
        return CasResult(reloaded, updated=cursor.rowcount == 1)

    async def mark_failed(self, transition_id: str, error: str) -> CasResult:
        transition = await self.get(transition_id)
        if transition is None:
            raise KeyError(transition_id)
        if transition.status in {TransitionStatus.COMPLETED, TransitionStatus.FAILED}:
            return CasResult(transition, updated=False)
        return await self.cas_status(
            transition_id,
            expected_status=transition.status,
            expected_version=transition.version,
            new_status=TransitionStatus.FAILED,
            error=error,
        )


class ScopeTransitionService:
    def __init__(
        self,
        repository: ScopeTransitionRepository,
        *,
        policy: RoutingPolicy | None = None,
    ) -> None:
        self.repository = repository
        self.policy = policy or RoutingPolicy()

    async def execute(
        self,
        *,
        origin_session_id: str,
        source_turn_id: str,
        query: str,
        subject: str,
        old_topic_id: str | None,
        initial_decision_id: str | None = None,
    ) -> ScopeExecution:
        begun = await self.repository.begin(
            origin_session_id=origin_session_id,
            source_turn_id=source_turn_id,
            query=query,
            subject=subject,
            old_topic_id=old_topic_id,
            initial_decision_id=initial_decision_id,
        )
        if begun.conflict:
            return ScopeExecution(
                begun.transition,
                begun.transition.second_decision,
                False,
                replayed=True,
                conflict=True,
            )
        if not begun.created:
            resumed = await self.resume(begun.transition.transition_id)
            return ScopeExecution(
                resumed.transition,
                resumed.second_decision,
                resumed.should_execute_second_action,
                replayed=not resumed.should_execute_second_action,
                cas_reloaded=resumed.cas_reloaded,
            )
        completed = await self.resume(begun.transition.transition_id)
        return ScopeExecution(
            completed.transition,
            completed.second_decision,
            completed.should_execute_second_action,
            cas_reloaded=completed.cas_reloaded,
        )

    async def resume(self, transition_id: str) -> ScopeExecution:
        transition = await self.repository.get(transition_id)
        if transition is None:
            raise KeyError(transition_id)
        cas_reloaded = False
        if transition.status is TransitionStatus.FAILED:
            return ScopeExecution(transition, transition.second_decision, False, replayed=True)
        handoff_claimed = False
        if transition.status is TransitionStatus.PENDING:
            result = await self.create_scope(transition_id)
            transition = result.transition
            cas_reloaded = cas_reloaded or not result.updated
        if transition.status is TransitionStatus.SCOPE_CREATED:
            result = await self.persist_second_decision(transition_id)
            transition = result.transition
            cas_reloaded = cas_reloaded or not result.updated
        if transition.status is TransitionStatus.SECOND_DECISION_PERSISTED:
            result = await self.repository.cas_status(
                transition_id,
                expected_status=TransitionStatus.SECOND_DECISION_PERSISTED,
                expected_version=transition.version,
                new_status=TransitionStatus.COMPLETED,
            )
            transition = result.transition
            cas_reloaded = cas_reloaded or not result.updated
            handoff_claimed = result.updated
        return ScopeExecution(
            transition,
            transition.second_decision,
            handoff_claimed,
            replayed=(
                transition.status is TransitionStatus.COMPLETED and not handoff_claimed
            ),
            cas_reloaded=cas_reloaded,
        )

    async def create_scope(self, transition_id: str) -> CasResult:
        transition = await self._require(transition_id)
        if transition.status is not TransitionStatus.PENDING:
            return CasResult(transition, updated=False)
        await self.repository.workspace.ensure_topic(
            session_id=transition.new_session_id,
            query=transition.subject,
            topic_id=transition.new_topic_id,
        )
        return await self.repository.cas_status(
            transition_id,
            expected_status=TransitionStatus.PENDING,
            expected_version=transition.version,
            new_status=TransitionStatus.SCOPE_CREATED,
        )

    async def persist_second_decision(self, transition_id: str) -> CasResult:
        transition = await self._require(transition_id)
        if transition.status is not TransitionStatus.SCOPE_CREATED:
            return CasResult(transition, updated=False)
        context = ResolvedContext(
            session_id=transition.new_session_id,
            active_topic_id=transition.new_topic_id,
            active_topic_subject=transition.subject,
            active_topic_entities=(transition.subject,),
            topic_ownership_validated=True,
        )
        classification = TurnClassification(
            semantic_intent=SemanticIntent.PITFALL_RESEARCH,
            confidence=1.0,
            candidate_subject=transition.subject,
            topic_relation_hint=TopicRelation.SAME_TOPIC,
            explicit_research_request=True,
            classifier_version="post-scope-transition-v1",
            diagnostics=("post_scope",),
        )
        decision = self.policy.decide(PolicyInput(classification=classification, context=context))
        payload = decision.model_dump(mode="json")
        payload["decision_phase"] = "post_scope"
        payload["transition_id"] = transition.transition_id
        return await self.repository.cas_status(
            transition_id,
            expected_status=TransitionStatus.SCOPE_CREATED,
            expected_version=transition.version,
            new_status=TransitionStatus.SECOND_DECISION_PERSISTED,
            second_decision_data=payload,
        )

    async def _require(self, transition_id: str) -> ScopeTransition:
        transition = await self.repository.get(transition_id)
        if transition is None:
            raise KeyError(transition_id)
        return transition


def build_scope_transition_service() -> ScopeTransitionService:
    workspace = ResearchWorkspaceStore()
    return ScopeTransitionService(ScopeTransitionRepository(workspace))


async def _fetch_identity(
    db: aiosqlite.Connection,
    origin_session_id: str,
    source_turn_id: str,
) -> tuple[object, ...] | None:
    rows = await db.execute_fetchall(
        _SELECT + " WHERE origin_session_id=? AND source_turn_id=?",
        (origin_session_id, source_turn_id),
    )
    return rows[0] if rows else None


async def _fetch_id(db: aiosqlite.Connection, transition_id: str) -> tuple[object, ...] | None:
    rows = await db.execute_fetchall(
        _SELECT + " WHERE transition_id=?",
        (transition_id,),
    )
    return rows[0] if rows else None


_SELECT = """
SELECT transition_id, origin_session_id, source_turn_id, payload_fingerprint,
       subject, old_topic_id, new_session_id, new_topic_id, initial_decision_id,
       status, version, second_decision_json, error, created_at, updated_at
FROM scope_transitions
"""


def _from_row(row: tuple[object, ...]) -> ScopeTransition:
    return ScopeTransition(
        transition_id=str(row[0]),
        origin_session_id=str(row[1]),
        source_turn_id=str(row[2]),
        payload_fingerprint=str(row[3]),
        subject=str(row[4]),
        old_topic_id=str(row[5]) if row[5] is not None else None,
        new_session_id=str(row[6]),
        new_topic_id=str(row[7]),
        initial_decision_id=str(row[8]),
        status=TransitionStatus(str(row[9])),
        version=int(str(row[10])),
        second_decision_data=json.loads(str(row[11])) if row[11] is not None else None,
        error=str(row[12]) if row[12] is not None else None,
        created_at=datetime.fromisoformat(str(row[13])).astimezone(UTC),
        updated_at=datetime.fromisoformat(str(row[14])).astimezone(UTC),
    )


async def _audit(
    db: aiosqlite.Connection,
    transition_id: str,
    from_status: TransitionStatus | None,
    to_status: TransitionStatus,
    version: int,
    now: datetime,
) -> None:
    await db.execute(
        """
        INSERT INTO scope_transition_audit(
            transition_id, from_status, to_status, version, occurred_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            transition_id,
            from_status.value if from_status else None,
            to_status.value,
            version,
            now.isoformat(),
        ),
    )


def _fingerprint(query: str, subject: str, old_topic_id: str | None) -> str:
    return hashlib.sha256(
        "\x1f".join((query.strip(), subject.strip(), old_topic_id or "")).encode("utf-8")
    ).hexdigest()


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _now() -> datetime:
    return datetime.now(tz=UTC)
