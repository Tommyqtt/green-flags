"""LangGraph GraphState definition."""

from __future__ import annotations

from typing import NotRequired, TypedDict

from greenflags.schemas import (
    ClarificationAssessment,
    FilteredCorpus,
    RawCorpus,
    ReflectionDecision,
    Report,
    SearchPlan,
    TraceEvent,
)


class GraphState(TypedDict):
    # ── Input ─────────────────────────────────────────────────────────────────
    user_query: str
    session_id: str
    requested_platforms: NotRequired[list[str]]

    # ── Loop control ──────────────────────────────────────────────────────────
    iteration: int  # increments each time Reflector loops back to Planner
    should_loop: bool

    # ── Planning ──────────────────────────────────────────────────────────────
    clarification_assessment: NotRequired[ClarificationAssessment | None]
    current_plan: SearchPlan | None
    plan_history: list[SearchPlan]

    # ── Data pipeline ─────────────────────────────────────────────────────────
    raw_corpus: RawCorpus | None
    filtered_corpus: FilteredCorpus | None

    # ── Output ────────────────────────────────────────────────────────────────
    report: Report | None
    reflection: ReflectionDecision | None

    # ── Streaming trace (forwarded to UI as SSE events) ───────────────────────
    trace_events: list[TraceEvent]
