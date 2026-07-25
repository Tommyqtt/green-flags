"""TTD API dispatch tests for Ultragoal G004."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from greenflags.routing.application import ChatTurnDispatcher
from greenflags.routing.models import RoutingAction, SemanticIntent
from greenflags.routing.supervisor import TurnSupervisor
from greenflags.tools.mcp_client import MCPClient


class StubBackend:
    def __init__(self, response: str | BaseException) -> None:
        self.response = response
        self.calls = 0

    async def complete(self, _prompt: str) -> str:
        self.calls += 1
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


class StubClarification:
    def sse_payload(self) -> dict[str, Any]:
        return {
            "correlation_id": "g004-correlation",
            "correlation_kind": "clarification",
            "status": "open",
            "expires_at": "2026-07-20T00:30:00+00:00",
            "session_id": "g004",
            "topic_id": None,
            "topic_scope": "__control__",
            "expected_slots": ["subject"],
            "message": "请补充具体避雷对象。",
        }


class StubClarificationService:
    def __init__(self) -> None:
        self.open_calls = 0

    async def open_clarification(self, **_kwargs: Any) -> StubClarification:
        self.open_calls += 1
        return StubClarification()


def _classification_response(intent: SemanticIntent) -> str:
    return json.dumps(
        {
            "semantic_intent": intent.value,
            "confidence": 0.92,
            "candidate_subject": None,
            "topic_relation_hint": "no_active_topic",
            "explicit_research_request": False,
            "classifier_version": "g004-stub-v1",
            "diagnostics": ["g004"],
        }
    )


def _decode(chunks: list[str]) -> list[dict[str, Any]]:
    return [
        json.loads(chunk.removeprefix("data: "))
        for chunk in chunks
        if chunk != "data: [DONE]\n\n"
    ]


def _dispatcher(case: str) -> ChatTurnDispatcher:
    if case == "unrelated":
        supervisor = TurnSupervisor(
            backend=StubBackend(_classification_response(SemanticIntent.UNRELATED))
        )
    elif case == "safe_fallback":
        supervisor = TurnSupervisor(backend=StubBackend(RuntimeError("provider unavailable")))
    else:
        supervisor = TurnSupervisor()
    return ChatTurnDispatcher(supervisor=supervisor)


@pytest.mark.parametrize(
    ("case", "query", "expected_intent", "expected_action"),
    [
        (
            "product_help",
            "请告诉我怎么使用green flag",
            SemanticIntent.PRODUCT_HELP,
            RoutingAction.INTRODUCE_PRODUCT,
        ),
        (
            "unrelated",
            "今天天气如何？",
            SemanticIntent.UNRELATED,
            RoutingAction.INTRODUCE_PRODUCT,
        ),
        (
            "underspecified",
            "帮我避雷一下",
            SemanticIntent.PITFALL_RESEARCH,
            RoutingAction.CLARIFY,
        ),
        (
            "safe_fallback",
            "请分析一下",
            SemanticIntent.UNKNOWN,
            RoutingAction.INTRODUCE_PRODUCT,
        ),
    ],
)
@pytest.mark.asyncio
async def test_non_research_dispatch_has_zero_research_side_effects(
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    query: str,
    expected_intent: SemanticIntent,
    expected_action: RoutingAction,
) -> None:
    import greenflags.api.chat as chat

    calls = {
        "workspace": 0,
        "research_contract": 0,
        "cache_read": 0,
        "cache_write": 0,
        "auth": 0,
        "rag": 0,
        "build_graph": 0,
        "crawler": 0,
        "redis_close": 0,
    }

    def forbidden_sync(name: str) -> Callable[..., Any]:
        def fail(*_args: Any, **_kwargs: Any) -> Any:
            calls[name] += 1
            raise AssertionError(f"non-research action reached {name}")

        return fail

    async def forbidden_async(name: str, *_args: Any, **_kwargs: Any) -> Any:
        calls[name] += 1
        raise AssertionError(f"non-research action reached {name}")

    monkeypatch.setattr(chat, "turn_dispatcher", _dispatcher(case), raising=False)
    clarification_service = StubClarificationService()
    monkeypatch.setattr(
        chat,
        "clarification_service_factory",
        lambda: clarification_service,
    )
    monkeypatch.setattr(chat, "ResearchWorkspaceStore", forbidden_sync("workspace"))
    monkeypatch.setattr(chat, "build_research_contract", forbidden_sync("research_contract"))
    monkeypatch.setattr(
        chat,
        "get_cached_report",
        lambda *args, **kwargs: forbidden_async("cache_read", *args, **kwargs),
    )
    monkeypatch.setattr(
        chat,
        "set_cached_report",
        lambda *args, **kwargs: forbidden_async("cache_write", *args, **kwargs),
    )
    monkeypatch.setattr(
        chat,
        "check_platform_readiness",
        lambda *args, **kwargs: forbidden_async("auth", *args, **kwargs),
    )
    monkeypatch.setattr(
        chat,
        "retrieve_relevant_context",
        lambda *args, **kwargs: forbidden_async("rag", *args, **kwargs),
    )
    monkeypatch.setattr(chat, "build_graph", forbidden_sync("build_graph"))
    monkeypatch.setattr(
        chat,
        "close_redis",
        lambda *args, **kwargs: forbidden_async("redis_close", *args, **kwargs),
    )

    async def forbidden_crawler(
        _client: MCPClient,
        _tool_name: str,
        _arguments: dict[str, Any],
    ) -> Any:
        calls["crawler"] += 1
        raise AssertionError("non-research action reached crawler/MCP")

    monkeypatch.setattr(MCPClient, "call_tool", forbidden_crawler)

    request = chat.ChatRequest(
        source_turn_id=f"turn-{case}",
        session_id=f"session-{case}",
        query=query,
    )
    chunks = [chunk async for chunk in chat._stream_graph(request)]
    events = _decode(chunks)

    expected_types = [
        "turn_ack",
        "turn_classified",
        "route_decision",
    ]
    if expected_action is RoutingAction.CLARIFY:
        expected_types.append("clarification_required")
    expected_types.append("chat_reply")
    assert [event["type"] for event in events] == expected_types
    assert events[0]["payload"]["source_turn_id"] == f"turn-{case}"
    assert events[1]["payload"]["intent"] == expected_intent.value
    assert events[2]["payload"]["action"] == expected_action.value
    assert "避雷" in events[-1]["payload"]["message"]
    assert not any(event["type"] == "error" for event in events)
    assert chunks[-1] == "data: [DONE]\n\n"
    assert calls == dict.fromkeys(calls, 0)
    assert clarification_service.open_calls == (
        1 if expected_action is RoutingAction.CLARIFY else 0
    )


@pytest.mark.asyncio
async def test_research_side_effect_boundary_opens_only_after_run_research_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import greenflags.api.chat as chat

    class ResearchBoundaryReached(RuntimeError):
        pass

    workspace_calls = 0

    def reach_workspace_boundary() -> Any:
        nonlocal workspace_calls
        workspace_calls += 1
        raise ResearchBoundaryReached

    monkeypatch.setattr(chat, "turn_dispatcher", _dispatcher("scoped"), raising=False)
    monkeypatch.setattr(chat, "ResearchWorkspaceStore", reach_workspace_boundary)

    request = chat.ChatRequest(
        source_turn_id="turn-scoped-research",
        session_id="session-scoped-research",
        query="租房合同避坑，重点看押金",
    )
    stream = chat._stream_graph(request)

    first = json.loads((await anext(stream)).removeprefix("data: "))
    second = json.loads((await anext(stream)).removeprefix("data: "))
    third = json.loads((await anext(stream)).removeprefix("data: "))
    with pytest.raises(ResearchBoundaryReached):
        await anext(stream)

    assert first["type"] == "turn_ack"
    assert second["type"] == "turn_classified"
    assert third["type"] == "route_decision"
    assert third["payload"]["action"] == RoutingAction.RUN_RESEARCH.value
    assert workspace_calls == 1
