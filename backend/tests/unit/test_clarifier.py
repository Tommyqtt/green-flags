"""Unit tests for Clarifier specificity assessment."""

from __future__ import annotations

import pytest

from greenflags.agents.clarifier import clarifier_node


def _state() -> dict:
    return {
        "user_query": "我想避雷日本签证办理中常见踩坑点",
        "session_id": "test-session",
        "iteration": 0,
        "current_plan": None,
        "plan_history": [],
        "raw_corpus": None,
        "filtered_corpus": None,
        "report": None,
        "reflection": None,
        "should_loop": False,
        "trace_events": [],
    }


@pytest.mark.asyncio
async def test_clarifier_flags_broad_japan_visa_query(monkeypatch):
    class VisaClarifierLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "{"
                        '"is_specific_enough":false,'
                        '"specificity_score":0.3,'
                        '"missing_dimensions":["年龄","职业/在读状态","资金证明","美国签证/旅行史"],'
                        '"clarification_questions":[{'
                        '"field":"occupation_status",'
                        '"question":"你目前是在职、学生、自由职业还是无业？",'
                        '"why_it_matters":"不同身份对应的材料稳定性风险不同。"'
                        "}],"
                        '"assumed_scope":["先按普通日本旅游签证检索"],'
                        '"search_implications":["补充检索在职证明、自由职业流水、白本护照、有美签等角度"]'
                        "}"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.clarifier.get_llm", lambda *_args, **_kwargs: VisaClarifierLLM())

    result = await clarifier_node(_state())
    assessment = result["clarification_assessment"]

    assert assessment.is_specific_enough is False
    assert "资金证明" in assessment.missing_dimensions
    assert assessment.clarification_questions[0].field == "occupation_status"
    assert result["trace_events"][-1].type.value == "clarification"


@pytest.mark.asyncio
async def test_clarifier_falls_back_for_visa_when_llm_fails(monkeypatch):
    class FailingLLM:
        async def ainvoke(self, _messages):
            raise RuntimeError("provider unavailable")

    monkeypatch.setattr("greenflags.agents.clarifier.get_llm", lambda *_args, **_kwargs: FailingLLM())

    result = await clarifier_node(_state())
    assessment = result["clarification_assessment"]

    assert assessment.is_specific_enough is False
    assert "旅行/签证史" in assessment.missing_dimensions
    assert len(assessment.clarification_questions) >= 3
