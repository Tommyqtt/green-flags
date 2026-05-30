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
  "pitfall_signals": ["<warning terms expected in results, e.g. 避雷, 踩坑>"]
}
"""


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

    user_message = f"User query: {state['user_query']}"
    if reflection_feedback:
        user_message += f"\n\nReflection feedback: {reflection_feedback}"

    llm = get_llm(settings.llm_planner_model)

    # TODO: replace with proper LiteLLM call once factory is implemented
    response = await llm.ainvoke([
        {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ])

    raw = response.content if hasattr(response, "content") else str(response)
    if raw.strip().startswith("```"):
        raw = raw.strip().split("\n", 1)[1].rsplit("```", 1)[0]
    plan_dict = json.loads(raw)

    plan = SearchPlan(
        refined_intent=plan_dict["refined_intent"],
        target_platforms=[Platform(p) for p in plan_dict.get("target_platforms", ["xhs", "zhihu"])],
        keyword_groups=[KeywordGroup(**kg) for kg in plan_dict["keyword_groups"]],
        expected_post_count_per_platform=plan_dict.get("expected_post_count_per_platform", 20),
        expected_depth=plan_dict.get("expected_depth", "shallow"),
        topic_entities=plan_dict.get("topic_entities", []),
        pitfall_signals=plan_dict.get("pitfall_signals", []),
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
