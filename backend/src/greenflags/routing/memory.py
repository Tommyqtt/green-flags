"""Topic-owned persisted memory resolution for routing decisions."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum

from greenflags.routing.models import MemoryAssessment, MemoryState, ResolvedContext
from greenflags.storage.research_workspace import CONTROL_TOPIC_INTENT, ResearchWorkspaceStore


class TopicResolutionStatus(StrEnum):
    RESOLVED = "resolved"
    NOT_FOUND = "not_found"
    OWNER_MISMATCH = "owner_mismatch"


@dataclass(frozen=True)
class TopicResolution:
    status: TopicResolutionStatus
    context: ResolvedContext | None


class TopicMemoryService:
    """Resolve and assess only an explicitly owned topic; never fall back broad."""

    def __init__(self, workspace: ResearchWorkspaceStore) -> None:
        self.workspace = workspace
        self.unfiltered_retry_count = 0

    async def resolve(self, *, session_id: str, topic_id: str) -> TopicResolution:
        await self.workspace.init()
        async with self.workspace.connect() as db:
            topic_rows = await db.execute_fetchall(
                "SELECT session_id, title, current_intent FROM topics WHERE id=?",
                (topic_id,),
            )
            if not topic_rows:
                return TopicResolution(TopicResolutionStatus.NOT_FOUND, None)
            owner_session_id, title, current_intent = topic_rows[0]
            if owner_session_id != session_id:
                return TopicResolution(TopicResolutionStatus.OWNER_MISMATCH, None)
            if current_intent == CONTROL_TOPIC_INTENT:
                return TopicResolution(TopicResolutionStatus.NOT_FOUND, None)
            recent_rows = await db.execute_fetchall(
                """
                SELECT content FROM messages
                WHERE session_id=? AND topic_id=?
                ORDER BY created_at DESC LIMIT 8
                """,
                (session_id, topic_id),
            )

        workspace_context = await self.workspace.build_context(
            session_id=session_id,
            topic_id=topic_id,
        )
        source_text = " ".join((str(title), str(current_intent), workspace_context.summary))
        entities = tuple(term for term in _ENTITY_TERMS if term in source_text)
        return TopicResolution(
            TopicResolutionStatus.RESOLVED,
            ResolvedContext(
                session_id=session_id,
                active_topic_id=topic_id,
                active_topic_subject=str(title or current_intent).strip() or None,
                active_topic_summary=workspace_context.summary,
                active_topic_entities=entities,
                recent_turns=tuple(str(row[0]) for row in reversed(recent_rows)),
                topic_ownership_validated=True,
            ),
        )

    async def assess(self, context: ResolvedContext) -> MemoryAssessment:
        topic_id = context.active_topic_id
        if topic_id is None:
            return _assessment(topic_id="none", state=MemoryState.UNKNOWN, artifact_ids=())
        async with self.workspace.connect() as db:
            report_rows = await db.execute_fetchall(
                """
                SELECT id FROM runs
                WHERE topic_id=? AND report_json IS NOT NULL
                ORDER BY completed_at DESC LIMIT 3
                """,
                (topic_id,),
            )
            evidence_rows = await db.execute_fetchall(
                """
                SELECT id FROM evidence_items
                WHERE topic_id=? AND excerpt != ''
                ORDER BY observed_at DESC LIMIT 12
                """,
                (topic_id,),
            )
        artifact_ids = tuple(str(row[0]) for row in [*report_rows, *evidence_rows])
        state = MemoryState.SUFFICIENT if artifact_ids else MemoryState.INSUFFICIENT
        return _assessment(topic_id=topic_id, state=state, artifact_ids=artifact_ids)


def build_topic_memory_service() -> TopicMemoryService:
    return TopicMemoryService(ResearchWorkspaceStore())


def _assessment(
    *,
    topic_id: str,
    state: MemoryState,
    artifact_ids: tuple[str, ...],
) -> MemoryAssessment:
    raw = "\x1f".join((topic_id, state.value, *artifact_ids))
    assessment_id = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    reasons = (
        ("topic-scoped persisted report/evidence selected",)
        if state is MemoryState.SUFFICIENT
        else ("topic-scoped persisted memory is empty",)
    )
    return MemoryAssessment(
        state=state,
        coverage_reasons=reasons,
        selected_artifact_ids=artifact_ids,
        memory_assessment_id=assessment_id,
    )


_ENTITY_TERMS = (
    "押金",
    "退租",
    "合同",
    "退款",
    "签证",
    "装修",
    "医美",
    "中介",
    "费用",
)
