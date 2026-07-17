"""Unit tests for Planner output parsing."""

from __future__ import annotations

import pytest

from greenflags.agents.planner import planner_node
from greenflags.schemas import ClarificationAssessment, ClarificationQuestion, Platform


def _planner_state() -> dict:
    return {
        "user_query": "第一次装修怎么避雷装修公司",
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
async def test_planner_tolerates_control_chars(monkeypatch):
    class ControlCharLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        '{'
                        '"refined_intent":"第一次装修避雷。\n重点看装修公司合同和增项。",'
                        '"target_platforms":["xhs","zhihu"],'
                        '"keyword_groups":[{"angle":"增项","keywords":["装修公司增项","装修踩坑"]}],'
                        '"expected_post_count_per_platform":20,'
                        '"expected_depth":"shallow",'
                        '"topic_entities":["装修公司"],'
                        '"pitfall_signals":["避雷","踩坑"]'
                        "}"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.planner.get_llm", lambda *_args, **_kwargs: ControlCharLLM())

    result = await planner_node(_planner_state())

    assert result["current_plan"].target_platforms == [Platform.XHS, Platform.ZHIHU]
    assert result["current_plan"].keyword_groups[0].keywords == ["装修公司增项", "装修踩坑"]


@pytest.mark.asyncio
async def test_planner_repairs_malformed_json_once(monkeypatch):
    class RepairingLLM:
        def __init__(self):
            self.calls = 0

        async def ainvoke(self, _messages):
            self.calls += 1
            content = (
                '{"refined_intent":"装修避雷","target_platforms":["xhs","zhihu"],'
                '"keyword_groups":[{"angle":"增项" "keywords":["装修公司增项"]}]}'
            )
            if self.calls > 1:
                content = (
                    '{'
                    '"refined_intent":"装修避雷",'
                    '"target_platforms":["xhs","zhihu"],'
                    '"keyword_groups":[{"angle":"增项","keywords":["装修公司增项"]}],'
                    '"expected_post_count_per_platform":20,'
                    '"expected_depth":"shallow",'
                    '"topic_entities":["装修公司"],'
                    '"pitfall_signals":["避雷","踩坑"]'
                    "}"
                )
            return type("Resp", (), {"content": content})()

    llm = RepairingLLM()
    monkeypatch.setattr("greenflags.agents.planner.get_llm", lambda *_args, **_kwargs: llm)

    result = await planner_node(_planner_state())

    assert llm.calls == 2
    assert result["current_plan"].topic_entities == ["装修公司"]


@pytest.mark.asyncio
async def test_planner_ignores_unsupported_platforms(monkeypatch):
    class UnsupportedPlatformLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        '{'
                        '"refined_intent":"旅游团避雷",'
                        '"target_platforms":["xhs","mafengwo"],'
                        '"keyword_groups":[{"angle":"低价团","keywords":["旅游团低价团避雷"]}],'
                        '"expected_post_count_per_platform":20,'
                        '"expected_depth":"shallow",'
                        '"topic_entities":["旅游团"],'
                        '"pitfall_signals":["避雷","低价团"]'
                        "}"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.planner.get_llm", lambda *_args, **_kwargs: UnsupportedPlatformLLM())

    result = await planner_node(_planner_state())

    assert result["current_plan"].target_platforms == [Platform.XHS]


@pytest.mark.asyncio
async def test_planner_preserves_requested_platforms(monkeypatch):
    class OmitsTiebaLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        '{'
                        '"refined_intent":"香港证券账户避雷",'
                        '"target_platforms":["xhs","zhihu"],'
                        '"keyword_groups":[{"angle":"开户被拒","keywords":["香港证券账户开户被拒"]}],'
                        '"expected_post_count_per_platform":20,'
                        '"expected_depth":"shallow",'
                        '"topic_entities":["香港证券账户"],'
                        '"pitfall_signals":["避雷","被拒"]'
                        "}"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.planner.get_llm", lambda *_args, **_kwargs: OmitsTiebaLLM())

    state = _planner_state()
    state["requested_platforms"] = ["xhs", "zhihu", "tieba", "weibo"]
    result = await planner_node(state)

    assert result["current_plan"].target_platforms == [
        Platform.XHS,
        Platform.ZHIHU,
        Platform.TIEBA,
        Platform.WEIBO,
    ]


@pytest.mark.asyncio
async def test_planner_normalizes_medium_expected_depth(monkeypatch):
    class MediumDepthLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        '{'
                        '"refined_intent":"装修报价避雷",'
                        '"target_platforms":["xhs","zhihu"],'
                        '"keyword_groups":[{"angle":"报价单","keywords":["装修报价单审核"]}],'
                        '"expected_post_count_per_platform":20,'
                        '"expected_depth":"medium",'
                        '"topic_entities":["装修报价单"],'
                        '"pitfall_signals":["避雷","增项"]'
                        "}"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.planner.get_llm", lambda *_args, **_kwargs: MediumDepthLLM())

    result = await planner_node(_planner_state())

    assert result["current_plan"].expected_depth == "deep"


@pytest.mark.asyncio
async def test_planner_uses_clarification_context(monkeypatch):
    class CapturingLLM:
        def __init__(self):
            self.messages = []

        async def ainvoke(self, messages):
            self.messages = messages
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "{"
                        '"refined_intent":"日本旅游签证按身份差异避雷",'
                        '"target_platforms":["xhs","zhihu"],'
                        '"keyword_groups":[{"angle":"自由职业流水","keywords":["日本签证 自由职业 流水 避雷"]}],'
                        '"expected_post_count_per_platform":20,'
                        '"expected_depth":"shallow",'
                        '"topic_entities":["日本签证"],'
                        '"pitfall_signals":["避雷","拒签"]'
                        "}"
                    )
                },
            )()

    llm = CapturingLLM()
    monkeypatch.setattr("greenflags.agents.planner.get_llm", lambda *_args, **_kwargs: llm)

    state = _planner_state()
    state["clarification_assessment"] = ClarificationAssessment(
        is_specific_enough=False,
        specificity_score=0.35,
        missing_dimensions=["职业/在读状态", "资金证明"],
        clarification_questions=[
            ClarificationQuestion(
                field="occupation_finances",
                question="你的职业/在读状态和资金证明是什么情况？",
                why_it_matters="不同身份材料风险不同。",
            )
        ],
        assumed_scope=["先按普通日本旅游签证检索"],
        search_implications=["补充检索自由职业流水、在职证明、资金证明角度"],
    )

    result = await planner_node(state)
    user_message = llm.messages[1]["content"]

    assert "Clarification context" in user_message
    assert "职业/在读状态" in user_message
    assert result["current_plan"].keyword_groups[0].angle == "自由职业流水"


@pytest.mark.asyncio
async def test_planner_parses_web_search_fields(monkeypatch):
    class WebSearchPlanLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "{"
                        '"refined_intent":"日本签证避雷",'
                        '"target_platforms":["xhs","zhihu"],'
                        '"keyword_groups":[{"angle":"材料风险","keywords":["日本签证材料避雷"]}],'
                        '"expected_post_count_per_platform":20,'
                        '"expected_depth":"shallow",'
                        '"topic_entities":["日本签证"],'
                        '"pitfall_signals":["避雷","拒签"],'
                        '"needs_web_search":true,'
                        '"web_queries":["日本旅游签证 材料 官方","日本签证 领区 要求"],'
                        '"web_search_goal":"补充官方材料要求和领区规则"'
                        "}"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.planner.get_llm", lambda *_args, **_kwargs: WebSearchPlanLLM())

    result = await planner_node(_planner_state())
    plan = result["current_plan"]

    assert plan.needs_web_search is True
    assert plan.web_queries == ["日本旅游签证 材料 官方", "日本签证 领区 要求"]
    assert plan.web_search_goal == "补充官方材料要求和领区规则"
