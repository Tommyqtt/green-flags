"""Unit tests for Planner output parsing."""

from __future__ import annotations

import pytest

from greenflags.agents.planner import planner_node
from greenflags.schemas import Platform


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
