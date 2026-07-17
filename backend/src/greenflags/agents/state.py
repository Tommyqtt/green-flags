"""LangGraph GraphState definition."""

from __future__ import annotations

from typing import NotRequired, TypedDict

from greenflags.schemas import (
    ClarificationAssessment,
    ConversationMemory,
    FilteredCorpus,
    RawCorpus,
    ReflectionDecision,
    Report,
    ResearchContract,
    RetrievalResult,
    SearchPlan,
    TraceEvent,
    WebCorpus,
)


class GraphState(TypedDict):
    # ── Input ─────────────────────────────────────────────────────────────────
    user_query: str
    session_id: str
    topic_id: NotRequired[str]
    run_id: NotRequired[str]
    requested_platforms: NotRequired[list[str]]
    evidence_context: NotRequired[str]
    turn_intent: NotRequired[str]
    research_contract: NotRequired[ResearchContract | None]
    conversation_memory: NotRequired[ConversationMemory | None]
    retrieved_context: NotRequired[list[RetrievalResult]]
    retrieval_branches: NotRequired[list[dict]]
    approval_request: NotRequired[dict | None]
    recovery_actions: NotRequired[list[dict]]
    evaluation_snapshot: NotRequired[dict | None]
    deep_mode: NotRequired[bool]

    # ── Loop control ──────────────────────────────────────────────────────────
    iteration: int  # increments each time Reflector loops back to Planner
    max_iterations: NotRequired[int]
    should_loop: bool

    # ── Planning ──────────────────────────────────────────────────────────────
    clarification_assessment: NotRequired[ClarificationAssessment | None]
    current_plan: SearchPlan | None
    plan_history: list[SearchPlan]

    # ── Data pipeline ─────────────────────────────────────────────────────────
    raw_corpus: RawCorpus | None
    filtered_corpus: FilteredCorpus | None
    web_corpus: NotRequired[WebCorpus | None]

    # ── Output ────────────────────────────────────────────────────────────────
    report: Report | None
    reflection: ReflectionDecision | None

    # ── Streaming trace (forwarded to UI as SSE events) ───────────────────────
    trace_events: list[TraceEvent]
