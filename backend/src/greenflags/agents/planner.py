"""
Planner Agent Node.

Responsibility: Translate vague user intent into a concrete SearchPlan with
multiple semantic keyword angles targeting Chinese UGC platforms.

Model: deepseek-chat (cheap, fast, Chinese-native)
"""

from __future__ import annotations

import json

import structlog

from greenflags.agents.state import GraphState
from greenflags.config import get_settings
from greenflags.llm.factory import get_llm
from greenflags.schemas import KeywordGroup, Platform, SearchPlan, TraceEvent, TraceEventType
from greenflags.tools.relevance import default_pitfall_signals_from_plan

logger = structlog.get_logger(__name__)
settings = get_settings()

PLANNER_SYSTEM_PROMPT = """\
You are a search planner for Chinese UGC research specialised in "避雷" (pitfall avoidance) queries.

Given a user query about avoiding pitfalls related to a topic, generate 3-5 distinct semantic angles.
Each angle should have 2-4 Chinese keywords that users actually type on Xiaohongshu/Zhihu/Tieba —
use colloquial terms like "避雷", "踩坑", "翻车", "血泪", "千万别", "后悔", "坑", etc.

If clarification_context is provided, use it to turn broad or underspecified questions into search angles
that expose situation-dependent pitfalls. Do not assume the user's missing profile details are true; search
for the variants called out by the clarifier.

Set needs_web_search=true when the topic depends on official rules, eligibility, materials,
contract/legal requirements, medical/financial constraints, prices, deadlines, or recent policy.
When needs_web_search=true, add 2-4 web_queries that would retrieve official or high-quality
general web sources. Keep UGC keyword_groups separate from web_queries.

If reflection_feedback is provided, focus on closing the identified gaps.

Respond ONLY with a JSON object matching this schema (no markdown fences):
{
  "refined_intent": "<one sentence describing user's true intent in Chinese>",
  "target_platforms": ["xhs", "zhihu"],
  "keyword_groups": [
    { "angle": "<angle name>", "keywords": ["<kw1>", "<kw2>"] }
  ],
  "expected_post_count_per_platform": 20,
  "expected_depth": "shallow",
  "topic_entities": ["<core topic noun phrases, e.g. 日本签证>"],
  "pitfall_signals": ["<warning terms expected in results, e.g. 避雷, 踩坑>"],
  "needs_web_search": true,
  "web_queries": ["<official/general web query, e.g. 日本旅游签证 材料 官方>"],
  "web_search_goal": "<what web evidence should clarify, e.g. 官方材料要求和领区规则>"
}
"""


def _strip_json_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
    return raw.strip()


def _load_plan_json(raw: str) -> dict:
    return json.loads(_strip_json_fences(raw), strict=False)


async def _repair_plan_json(llm, raw: str) -> dict:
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
            "content": f"Repair this search-plan JSON so Python json.loads can parse it:\n{raw}",
        },
    ])
    repaired = response.content if hasattr(response, "content") else str(response)
    return _load_plan_json(repaired)


def _parse_target_platforms(raw_platforms: list[str] | None) -> list[Platform]:
    platforms: list[Platform] = []
    for value in raw_platforms or ["xhs", "zhihu"]:
        try:
            platform = Platform(value)
        except ValueError:
            logger.warning("planner_unsupported_platform_ignored", platform=value)
            continue
        if platform not in platforms:
            platforms.append(platform)

    if not platforms:
        platforms = [Platform.XHS, Platform.ZHIHU]
    return platforms


def _parse_expected_depth(raw_depth: str | None) -> str:
    if raw_depth in {"shallow", "deep"}:
        return raw_depth
    if raw_depth == "medium":
        return "deep"
    if raw_depth is not None:
        logger.warning("planner_unsupported_expected_depth_ignored", expected_depth=raw_depth)
    return "shallow"


async def planner_node(state: GraphState) -> GraphState:
    """Generate a SearchPlan from the user query (or refine based on reflection feedback)."""
    logger.info("planner_node_start", iteration=state["iteration"], query=state["user_query"])

    reflection = state.get("reflection")
    reflection_feedback: str | None = None
    if reflection and not reflection.is_sufficient:
        gaps_str = "; ".join(reflection.gaps)
        kw_str = ", ".join(reflection.suggested_new_keywords)
        reflection_feedback = (
            f"Previous report was insufficient. Gaps: {gaps_str}. "
            f"Suggested additional keywords: {kw_str}"
        )

    requested_platforms = state.get("requested_platforms")
    user_message = f"User query: {state['user_query']}"
    evidence_context = state.get("evidence_context") or ""
    if evidence_context:
        user_message += (
            "\n\nPrior session evidence for this topic:\n"
            f"{evidence_context}\n\n"
            "Use this as background for follow-up intent. Generate new keywords that deepen, "
            "verify, or expand the user's current question rather than merely repeating the "
            "same search."
        )
    if requested_platforms:
        user_message += (
            "\nRequested platforms from caller: "
            f"{', '.join(requested_platforms)}. Preserve these platforms exactly in target_platforms."
        )
    clarification = state.get("clarification_assessment")
    if clarification:
        user_message += (
            "\n\nClarification context:"
            f"\n- is_specific_enough: {clarification.is_specific_enough}"
            f"\n- missing_dimensions: {', '.join(clarification.missing_dimensions)}"
            f"\n- assumed_scope: {'; '.join(clarification.assumed_scope)}"
            f"\n- search_implications: {'; '.join(clarification.search_implications)}"
        )
    if reflection_feedback:
        user_message += f"\n\nReflection feedback: {reflection_feedback}"

    llm = get_llm(settings.llm_planner_model)

    # TODO: replace with proper LiteLLM call once factory is implemented
    response = await llm.ainvoke([
        {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ])

    raw = response.content if hasattr(response, "content") else str(response)
    try:
        plan_dict = _load_plan_json(raw)
    except json.JSONDecodeError as exc:
        logger.warning("planner_json_parse_failed", error=str(exc))
        plan_dict = await _repair_plan_json(llm, raw)

    plan = SearchPlan(
        refined_intent=plan_dict["refined_intent"],
        target_platforms=_parse_target_platforms(requested_platforms or plan_dict.get("target_platforms")),
        keyword_groups=[KeywordGroup(**kg) for kg in plan_dict["keyword_groups"]],
        expected_post_count_per_platform=plan_dict.get("expected_post_count_per_platform", 20),
        expected_depth=_parse_expected_depth(plan_dict.get("expected_depth")),
        topic_entities=plan_dict.get("topic_entities", []),
        pitfall_signals=plan_dict.get("pitfall_signals", []),
        needs_web_search=plan_dict.get("needs_web_search", False),
        web_queries=plan_dict.get("web_queries", []),
        web_search_goal=plan_dict.get("web_search_goal", ""),
    )
    if not plan.pitfall_signals:
        plan = plan.model_copy(update={"pitfall_signals": default_pitfall_signals_from_plan(plan)})
    if not plan.topic_entities and plan.keyword_groups:
        plan = plan.model_copy(update={"topic_entities": [kg.angle for kg in plan.keyword_groups if kg.angle]})

    logger.info("planner_node_done", angles=len(plan.keyword_groups), platforms=plan.target_platforms)

    trace_event = TraceEvent(
        type=TraceEventType.PLAN,
        payload={"keyword_groups": [kg.model_dump() for kg in plan.keyword_groups]},
    )

    return {
        **state,
        "current_plan": plan,
        "plan_history": state["plan_history"] + [plan],
        "trace_events": state["trace_events"] + [trace_event],
    }
