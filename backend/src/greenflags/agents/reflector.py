"""
Reflector Agent Node.

Responsibility: Evaluate whether the report is "good enough" or needs another
iteration. Hard limit: MAX_ITERATIONS to prevent runaway cost.

Heuristics checked:
1. Coverage — did we touch all major angles the user might care about?
2. Diversity — sources spread across platforms?
3. Specificity — sections concrete or hand-wavy?
4. Citation density — do claims have backing?
"""

from __future__ import annotations

import json

import structlog

from greenflags.agents.state import GraphState
from greenflags.config import get_settings
from greenflags.llm.factory import get_llm
from greenflags.schemas import ReflectionDecision, TraceEvent, TraceEventType

logger = structlog.get_logger(__name__)
settings = get_settings()

REFLECTOR_SYSTEM_PROMPT = """\
You are a quality evaluator for Chinese UGC research reports.

Evaluate the report against the original user query and produce a JSON assessment.
Check:
1. Coverage: does the report address the key pitfall angles a user would care about?
2. Source diversity: are multiple platforms represented?
3. Specificity: are sections concrete (real examples, numbers) vs. vague?
4. Citation density: every section should have ≥1 citation.

Respond ONLY with a JSON object (no markdown fences):
{
  "is_sufficient": true|false,
  "score": 0.0-1.0,
  "gaps": ["missing X", "Y not covered"],
  "suggested_new_keywords": ["keyword1", "keyword2"],
  "max_iterations_reached": false
}

If score >= 0.75, set is_sufficient = true.
"""


def _strip_json_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
    return raw.strip()


def _load_reflection_json(raw: str) -> dict:
    return json.loads(_strip_json_fences(raw), strict=False)


async def _repair_reflection_json(llm, raw: str) -> dict:
    response = await llm.ainvoke([
        {
            "role": "system",
            "content": (
                "You repair malformed JSON. Return ONLY one valid JSON object. "
                "Do not add facts, remove facts, or wrap the output in markdown."
            ),
        },
        {
            "role": "user",
            "content": f"Repair this reflection JSON so Python json.loads can parse it:\n{raw}",
        },
    ])
    repaired = response.content if hasattr(response, "content") else str(response)
    return _load_reflection_json(repaired)


async def reflector_node(state: GraphState) -> GraphState:
    """Evaluate report quality and decide whether to loop."""
    iteration = state["iteration"]
    report = state["report"]
    max_iter = max(1, int(state.get("max_iterations") or settings.max_iterations))

    # Hard stop — never allow infinite loops
    if iteration >= max_iter:
        logger.info("reflector_max_iterations_reached", iteration=iteration)
        reflection = ReflectionDecision(
            is_sufficient=True,
            score=0.0,
            gaps=[],
            suggested_new_keywords=[],
            max_iterations_reached=True,
        )
        return {
            **state,
            "reflection": reflection,
            "should_loop": False,
            "iteration": iteration + 1,
        }

    if report is None:
        raise ValueError("reflector_node called without a report")

    sections_summary = "\n".join(
        f"- {s.heading} [{s.risk_level}]: {len(s.citations)} citations" for s in report.sections
    )
    user_msg = (
        f"User query: {state['user_query']}\n\n"
        f"Report title: {report.title}\n"
        f"Summary: {report.summary}\n"
        f"Sections:\n{sections_summary}"
    )

    llm = get_llm(settings.llm_reflector_model)
    response = await llm.ainvoke([
        {"role": "system", "content": REFLECTOR_SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ])

    raw = response.content if hasattr(response, "content") else str(response)
    try:
        reflection_dict = _load_reflection_json(raw)
    except json.JSONDecodeError as exc:
        logger.warning("reflector_json_parse_failed", error=str(exc))
        reflection_dict = await _repair_reflection_json(llm, raw)
    next_iteration = iteration + 1
    max_iterations_reached = next_iteration >= max_iter
    reflection_dict["max_iterations_reached"] = max_iterations_reached

    reflection = ReflectionDecision(**reflection_dict)
    should_loop = (not reflection.is_sufficient) and not max_iterations_reached

    logger.info(
        "reflector_node_done",
        score=reflection.score,
        is_sufficient=reflection.is_sufficient,
        should_loop=should_loop,
        iteration=iteration,
        max_iterations_reached=max_iterations_reached,
    )

    trace_event = TraceEvent(
        type=TraceEventType.REFLECTION,
        payload={
            "score": reflection.score,
            "is_sufficient": reflection.is_sufficient,
            "gaps": reflection.gaps,
        },
    )

    return {
        **state,
        "reflection": reflection,
        "should_loop": should_loop,
        "iteration": next_iteration,
        "trace_events": state["trace_events"] + [trace_event],
    }
