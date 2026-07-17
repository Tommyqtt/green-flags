"""Unit tests for Reflector loop decisions."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from greenflags.agents.reflector import reflector_node
from greenflags.schemas import Citation, Platform, Report, ReportSection


def _report() -> Report:
    return Report(
        title="日本签证避雷",
        summary="材料真实性和代办风险需要重点核对。",
        sections=[
            ReportSection(
                heading="材料造假风险",
                risk_level="high",
                description="帖子提到代办材料不真实会带来拒签风险。",
                citations=[
                    Citation(
                        platform=Platform.XHS,
                        author_pseudonym="用户A",
                        excerpt="代办材料没有按领区要求准备",
                        url="https://example.com/p1",
                    )
                ],
                recommended_action="逐项核对领区材料要求，不要交虚假证明。",
            )
        ],
        sources_used=1,
        generated_at=datetime.now(tz=UTC),
    )


def _state(iteration: int = 0) -> dict:
    return {
        "user_query": "我想避雷办理日本签证",
        "session_id": "test-session",
        "iteration": iteration,
        "current_plan": None,
        "plan_history": [],
        "raw_corpus": None,
        "filtered_corpus": None,
        "report": _report(),
        "reflection": None,
        "should_loop": False,
        "trace_events": [],
    }


@pytest.mark.asyncio
async def test_reflector_loops_when_report_is_insufficient(monkeypatch):
    class InsufficientLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        '{'
                        '"is_sufficient":false,'
                        '"score":0.42,'
                        '"gaps":["缺少领区差异"],'
                        '"suggested_new_keywords":["日本签证 领区 材料"],'
                        '"max_iterations_reached":false'
                        "}"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.reflector.get_llm", lambda *_args, **_kwargs: InsufficientLLM())

    result = await reflector_node(_state())

    assert result["should_loop"] is True
    assert result["iteration"] == 1
    assert result["reflection"].gaps == ["缺少领区差异"]
    assert result["reflection"].suggested_new_keywords == ["日本签证 领区 材料"]
    assert result["trace_events"]


@pytest.mark.asyncio
async def test_reflector_stops_when_report_is_sufficient(monkeypatch):
    class SufficientLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "```json\n"
                        '{'
                        '"is_sufficient":true,'
                        '"score":0.82,'
                        '"gaps":[],'
                        '"suggested_new_keywords":[],'
                        '"max_iterations_reached":false'
                        "}"
                        "\n```"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.reflector.get_llm", lambda *_args, **_kwargs: SufficientLLM())

    result = await reflector_node(_state())

    assert result["should_loop"] is False
    assert result["iteration"] == 1
    assert result["reflection"].is_sufficient is True


@pytest.mark.asyncio
async def test_reflector_respects_state_max_iterations(monkeypatch):
    class InsufficientLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "{"
                        '"is_sufficient":false,'
                        '"score":0.42,'
                        '"gaps":["缺少领区差异"],'
                        '"suggested_new_keywords":["日本签证 领区 材料"],'
                        '"max_iterations_reached":false'
                        "}"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.reflector.get_llm", lambda *_args, **_kwargs: InsufficientLLM())

    result = await reflector_node({**_state(), "max_iterations": 1})

    assert result["should_loop"] is False
    assert result["iteration"] == 1
    assert result["reflection"].max_iterations_reached is True


@pytest.mark.asyncio
async def test_reflector_hard_stops_at_max_iterations(monkeypatch):
    class UnexpectedLLM:
        async def ainvoke(self, _messages):
            raise AssertionError("reflector should not call LLM after max_iterations")

    monkeypatch.setattr("greenflags.agents.reflector.settings.max_iterations", 2)
    monkeypatch.setattr("greenflags.agents.reflector.get_llm", lambda *_args, **_kwargs: UnexpectedLLM())

    result = await reflector_node(_state(iteration=2))

    assert result["should_loop"] is False
    assert result["iteration"] == 3
    assert result["reflection"].max_iterations_reached is True


@pytest.mark.asyncio
async def test_reflector_repairs_malformed_json_once(monkeypatch):
    class RepairingLLM:
        def __init__(self):
            self.calls = 0

        async def ainvoke(self, _messages):
            self.calls += 1
            content = '{"is_sufficient":false "score":0.4}'
            if self.calls > 1:
                content = (
                    '{'
                    '"is_sufficient":false,'
                    '"score":0.4,'
                    '"gaps":["缺少在职证明"],'
                    '"suggested_new_keywords":["日本签证 在职证明"],'
                    '"max_iterations_reached":false'
                    "}"
                )
            return type("Resp", (), {"content": content})()

    llm = RepairingLLM()
    monkeypatch.setattr("greenflags.agents.reflector.get_llm", lambda *_args, **_kwargs: llm)

    result = await reflector_node(_state())

    assert llm.calls == 2
    assert result["should_loop"] is True
    assert result["reflection"].gaps == ["缺少在职证明"]
