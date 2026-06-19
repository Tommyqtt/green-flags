"""
Clarifier Agent Node.

Responsibility: Decide whether the user's pitfall-avoidance question has enough
context for a specific answer, and identify missing profile details that should
shape search angles and final caveats.
"""

from __future__ import annotations

import json

import structlog

from greenflags.agents.state import GraphState
from greenflags.config import get_settings
from greenflags.llm.factory import get_llm
from greenflags.schemas import (
    ClarificationAssessment,
    ClarificationQuestion,
    TraceEvent,
    TraceEventType,
)

logger = structlog.get_logger(__name__)
settings = get_settings()

CLARIFIER_SYSTEM_PROMPT = """\
You are a clarification agent for a Chinese UGC pitfall researcher.

Your job is to decide whether the user's question is specific enough to produce
a useful, personalized "避雷" report. Many topics need profile details because
the real pitfalls change by user situation.

For visa/immigration questions, consider whether the query includes details like:
- visa type and destination
- applicant age
- occupation/student status
- financial proof, income, savings, tax/social-security records
- travel history and whether the applicant has US/Schengen/UK/etc. visas
- prior rejection history
- city/consulate/agency vs self-application
- timing, family status, invitation/sponsor details

For other domains, infer the equivalent decision-making dimensions.

Do not ask for private identifiers. Ask only for the minimum context that would
change the search strategy or final recommendation.

Respond ONLY with a JSON object matching this schema (no markdown fences):
{
  "is_specific_enough": false,
  "specificity_score": 0.35,
  "missing_dimensions": ["职业/在读状态", "资金证明", "旅行/签证史"],
  "clarification_questions": [
    {
      "field": "occupation_status",
      "question": "你目前是在职、自由职业、学生还是无业？",
      "why_it_matters": "不同身份对应的材料、流水和稳定性风险不同。"
    }
  ],
  "assumed_scope": ["先按普通旅游签/单次申请的常见情况检索"],
  "search_implications": ["补充检索在职证明、自由职业流水、白本护照、美国签证对日本签证影响等角度"]
}
"""


def _strip_json_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
    return raw.strip()


def _load_assessment_json(raw: str) -> dict:
    return json.loads(_strip_json_fences(raw), strict=False)


async def _repair_assessment_json(llm, raw: str) -> dict:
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
            "content": f"Repair this clarification JSON so Python json.loads can parse it:\n{raw}",
        },
    ])
    repaired = response.content if hasattr(response, "content") else str(response)
    return _load_assessment_json(repaired)


def _questions(raw_questions: list[dict] | None) -> list[ClarificationQuestion]:
    questions = []
    for item in raw_questions or []:
        try:
            questions.append(ClarificationQuestion(**item))
        except Exception as exc:
            logger.warning("clarifier_question_parse_failed", error=str(exc), raw=item)
    return questions


def _heuristic_assessment(query: str) -> ClarificationAssessment:
    """Fail-soft assessment for common high-variance topics."""
    if any(term in query for term in ("签证", "申根", "美签", "日签", "拒签")):
        return ClarificationAssessment(
            is_specific_enough=False,
            specificity_score=0.35,
            missing_dimensions=["签证类型", "年龄", "职业/在读状态", "资金证明", "旅行/签证史", "申请方式"],
            clarification_questions=[
                ClarificationQuestion(
                    field="visa_type",
                    question="你要办的是旅游、探亲、商务还是留学/工作签证？",
                    why_it_matters="不同签证类型的材料红线和常见拒签原因不同。",
                ),
                ClarificationQuestion(
                    field="occupation_finances",
                    question="你的职业/在读状态、收入流水和存款证明大概是什么情况？",
                    why_it_matters="职业稳定性和资金证明会影响材料准备重点。",
                ),
                ClarificationQuestion(
                    field="travel_history",
                    question="你是否有美国、申根、英国等发达国家签证或既往拒签记录？",
                    why_it_matters="旅行史和拒签史会改变需要重点排查的风险。",
                ),
            ],
            assumed_scope=["先按普通日本旅游签证、首次或常规申请场景检索"],
            search_implications=[
                "覆盖旅游签、白本护照、在职证明、自由职业流水、资金证明、美国签证/申根签证影响、拒签补救等角度"
            ],
        )

    return ClarificationAssessment(
        is_specific_enough=True,
        specificity_score=0.7,
        missing_dimensions=[],
        clarification_questions=[],
        assumed_scope=["按用户原始问题检索常见踩坑点"],
        search_implications=[],
    )


async def clarifier_node(state: GraphState) -> GraphState:
    """Assess question specificity before planning searches."""
    query = state["user_query"]
    logger.info("clarifier_node_start", query=query)

    llm = get_llm(settings.llm_clarifier_model)
    try:
        response = await llm.ainvoke([
            {"role": "system", "content": CLARIFIER_SYSTEM_PROMPT},
            {"role": "user", "content": f"User query: {query}"},
        ])
        raw = response.content if hasattr(response, "content") else str(response)
        try:
            assessment_dict = _load_assessment_json(raw)
        except json.JSONDecodeError as exc:
            logger.warning("clarifier_json_parse_failed", error=str(exc))
            assessment_dict = await _repair_assessment_json(llm, raw)

        assessment = ClarificationAssessment(
            is_specific_enough=assessment_dict.get("is_specific_enough", True),
            specificity_score=assessment_dict.get("specificity_score", 0.7),
            missing_dimensions=assessment_dict.get("missing_dimensions", []),
            clarification_questions=_questions(assessment_dict.get("clarification_questions")),
            assumed_scope=assessment_dict.get("assumed_scope", []),
            search_implications=assessment_dict.get("search_implications", []),
        )
    except Exception as exc:
        logger.warning("clarifier_failed_using_heuristic", error=str(exc))
        assessment = _heuristic_assessment(query)

    logger.info(
        "clarifier_node_done",
        is_specific_enough=assessment.is_specific_enough,
        specificity_score=assessment.specificity_score,
        missing_dimensions=assessment.missing_dimensions,
    )

    trace_event = TraceEvent(
        type=TraceEventType.CLARIFICATION,
        payload=assessment.model_dump(mode="json"),
    )

    return {
        **state,
        "clarification_assessment": assessment,
        "trace_events": state["trace_events"] + [trace_event],
    }
