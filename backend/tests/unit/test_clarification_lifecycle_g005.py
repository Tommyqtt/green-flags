"""TTD tests for G005 durable blocking clarification lifecycle."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
import pytest

from greenflags.routing.application import ChatTurnDispatcher
from greenflags.routing.correlations import (
    CONTROL_SCOPE,
    ClarificationRepository,
    ClarificationService,
    ConsumeOutcome,
    CorrelationStatus,
)
from greenflags.routing.models import RoutingAction
from greenflags.routing.supervisor import TurnSupervisor
from greenflags.storage.research_workspace import ResearchWorkspaceStore
from greenflags.tools.mcp_client import MCPClient


class MutableClock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value


def _service(tmp_path: Path, *, clock: MutableClock | None = None) -> ClarificationService:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    repository = ClarificationRepository(workspace, clock=clock)
    return ClarificationService(repository)


def _decode(chunks: list[str]) -> list[dict[str, Any]]:
    return [
        json.loads(chunk.removeprefix("data: "))
        for chunk in chunks
        if chunk != "data: [DONE]\n\n"
    ]


def _install_research_spies(monkeypatch: pytest.MonkeyPatch, chat: Any) -> dict[str, int]:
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
            raise AssertionError(f"clarification route reached research side effect: {name}")

        return fail

    async def forbidden_async(name: str, *_args: Any, **_kwargs: Any) -> Any:
        calls[name] += 1
        raise AssertionError(f"clarification route reached research side effect: {name}")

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
        raise AssertionError("clarification route reached crawler/MCP")

    monkeypatch.setattr(MCPClient, "call_tool", forbidden_crawler)
    return calls


@pytest.mark.asyncio
async def test_repository_opens_30_minute_control_scope_and_audits(tmp_path: Path) -> None:
    now = datetime(2026, 7, 20, 0, 0, tzinfo=UTC)
    clock = MutableClock(now)
    service = _service(tmp_path, clock=clock)

    correlation = await service.open_clarification(
        session_id="session-1",
        source_turn_id="turn-1",
        question="请补充具体避雷对象。",
    )

    assert correlation.status is CorrelationStatus.OPEN
    assert correlation.session_id == "session-1"
    assert correlation.topic_scope == CONTROL_SCOPE
    assert correlation.topic_id is None
    assert correlation.expected_slots == ("subject",)
    assert correlation.expires_at == now + timedelta(minutes=30)
    assert len(correlation.correlation_id) >= 24
    assert await service.repository.get(correlation.correlation_id) == correlation
    audit = await service.repository.list_audit(correlation.correlation_id)
    assert [(row.event_type, row.to_status) for row in audit] == [
        ("opened", CorrelationStatus.OPEN)
    ]

    async with aiosqlite.connect(service.repository.workspace.db_path) as db:
        run_count = (await db.execute_fetchall("SELECT COUNT(*) FROM runs"))[0][0]
        session_count = (await db.execute_fetchall("SELECT COUNT(*) FROM sessions"))[0][0]
    assert run_count == 0
    assert session_count == 0


@pytest.mark.asyncio
async def test_correlation_schema_preserves_existing_workspace_rows(tmp_path: Path) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic = await workspace.ensure_topic(
        session_id="existing-session",
        query="租房合同避坑",
    )
    await workspace.record_message(
        session_id="existing-session",
        topic_id=topic.id,
        role="user",
        content="租房合同避坑",
    )
    run_id = await workspace.create_run(
        session_id="existing-session",
        topic_id=topic.id,
        query="租房合同避坑",
        platforms=["xhs"],
        mode="research_run",
    )
    before = await workspace.get_session_detail("existing-session")
    service = ClarificationService(ClarificationRepository(workspace))

    await service.open_clarification(
        session_id="control-session",
        source_turn_id="control-turn",
        question="subject?",
    )

    assert await workspace.get_session_detail("existing-session") == before
    async with aiosqlite.connect(workspace.db_path) as db:
        run_rows = await db.execute_fetchall("SELECT id FROM runs")
    assert run_rows == [(run_id,)]


@pytest.mark.asyncio
async def test_new_open_clarification_supersedes_prior_scope_atomically(tmp_path: Path) -> None:
    service = _service(tmp_path)
    first = await service.open_clarification(
        session_id="session-1",
        source_turn_id="turn-1",
        question="first",
    )

    second = await service.open_clarification(
        session_id="session-1",
        source_turn_id="turn-2",
        question="second",
    )

    reloaded_first = await service.repository.get(first.correlation_id)
    assert reloaded_first is not None
    assert reloaded_first.status is CorrelationStatus.SUPERSEDED
    assert reloaded_first.superseded_by == second.correlation_id
    assert second.status is CorrelationStatus.OPEN
    audit = await service.repository.list_audit(first.correlation_id)
    assert audit[-1].event_type == "superseded"
    assert audit[-1].to_status is CorrelationStatus.SUPERSEDED


@pytest.mark.asyncio
async def test_atomic_consume_has_one_winner_and_audits(tmp_path: Path) -> None:
    service = _service(tmp_path)
    correlation = await service.open_clarification(
        session_id="session-1",
        source_turn_id="turn-1",
        question="subject?",
    )

    first, second = await asyncio.gather(
        service.consume(correlation.correlation_id, session_id="session-1"),
        service.consume(correlation.correlation_id, session_id="session-1"),
    )

    assert {first.outcome, second.outcome} == {
        ConsumeOutcome.CONSUMED,
        ConsumeOutcome.ALREADY_CONSUMED,
    }
    reloaded = await service.repository.get(correlation.correlation_id)
    assert reloaded is not None
    assert reloaded.status is CorrelationStatus.CONSUMED
    audit = await service.repository.list_audit(correlation.correlation_id)
    assert [row.event_type for row in audit].count("consumed") == 1


@pytest.mark.asyncio
async def test_expired_and_cross_session_consume_fail_closed(tmp_path: Path) -> None:
    now = datetime(2026, 7, 20, 0, 0, tzinfo=UTC)
    clock = MutableClock(now)
    service = _service(tmp_path, clock=clock)
    correlation = await service.open_clarification(
        session_id="session-1",
        source_turn_id="turn-1",
        question="subject?",
    )

    wrong_owner = await service.consume(correlation.correlation_id, session_id="session-2")
    assert wrong_owner.outcome is ConsumeOutcome.OWNER_MISMATCH

    clock.value = now + timedelta(minutes=31)
    expired = await service.consume(correlation.correlation_id, session_id="session-1")
    assert expired.outcome is ConsumeOutcome.EXPIRED
    assert expired.correlation is not None
    assert expired.correlation.status is CorrelationStatus.EXPIRED


@pytest.mark.asyncio
async def test_initial_clarification_persists_and_has_zero_research_side_effects(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    service = _service(tmp_path)
    monkeypatch.setattr(chat, "clarification_service_factory", lambda: service, raising=False)
    monkeypatch.setattr(
        chat,
        "turn_dispatcher",
        ChatTurnDispatcher(supervisor=TurnSupervisor()),
    )
    calls = _install_research_spies(monkeypatch, chat)

    request = chat.ChatRequest(
        source_turn_id="turn-clarify",
        session_id="session-clarify",
        query="帮我避雷一下",
    )
    chunks = [chunk async for chunk in chat._stream_graph(request)]
    events = _decode(chunks)

    assert [event["type"] for event in events] == [
        "turn_ack",
        "turn_classified",
        "route_decision",
        "clarification_required",
        "chat_reply",
    ]
    assert events[2]["payload"]["action"] == RoutingAction.CLARIFY.value
    correlation_payload = events[3]["payload"]
    assert correlation_payload["correlation_kind"] == "clarification"
    assert correlation_payload["status"] == "open"
    assert correlation_payload["session_id"] == "session-clarify"
    assert correlation_payload["topic_scope"] == CONTROL_SCOPE
    assert correlation_payload["expected_slots"] == ["subject"]
    assert correlation_payload["correlation_id"]
    assert "避雷" in events[4]["payload"]["message"]
    assert calls == dict.fromkeys(calls, 0)

    persisted = await service.repository.get(correlation_payload["correlation_id"])
    assert persisted is not None
    assert persisted.status is CorrelationStatus.OPEN


@pytest.mark.asyncio
async def test_exact_correlated_concrete_reply_consumes_then_may_enter_research(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    class ResearchBoundaryReached(RuntimeError):
        pass

    service = _service(tmp_path)
    correlation = await service.open_clarification(
        session_id="session-1",
        source_turn_id="turn-question",
        question="subject?",
    )
    monkeypatch.setattr(chat, "clarification_service_factory", lambda: service, raising=False)
    monkeypatch.setattr(
        chat,
        "turn_dispatcher",
        ChatTurnDispatcher(supervisor=TurnSupervisor()),
    )
    monkeypatch.setattr(
        chat,
        "ResearchWorkspaceStore",
        lambda: (_ for _ in ()).throw(ResearchBoundaryReached()),
    )

    request = chat.ChatRequest(
        source_turn_id="turn-answer",
        session_id="session-1",
        reply_to_correlation_id=correlation.correlation_id,
        query="租房合同，重点看押金",
    )
    stream = chat._stream_graph(request)
    events = [json.loads((await anext(stream)).removeprefix("data: ")) for _ in range(4)]
    with pytest.raises(ResearchBoundaryReached):
        await anext(stream)

    assert [event["type"] for event in events] == [
        "turn_ack",
        "correlation_status",
        "turn_classified",
        "route_decision",
    ]
    assert events[1]["payload"]["status"] == ConsumeOutcome.CONSUMED.value
    assert events[2]["payload"]["intent"] == "pitfall_research"
    assert events[3]["payload"]["action"] == RoutingAction.RUN_RESEARCH.value
    persisted = await service.repository.get(correlation.correlation_id)
    assert persisted is not None
    assert persisted.status is CorrelationStatus.CONSUMED


@pytest.mark.asyncio
async def test_vague_correlated_reply_is_consumed_but_reclarifies_without_research(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    service = _service(tmp_path)
    correlation = await service.open_clarification(
        session_id="session-1",
        source_turn_id="turn-question",
        question="subject?",
    )
    monkeypatch.setattr(chat, "clarification_service_factory", lambda: service, raising=False)
    monkeypatch.setattr(
        chat,
        "turn_dispatcher",
        ChatTurnDispatcher(supervisor=TurnSupervisor()),
    )
    calls = _install_research_spies(monkeypatch, chat)

    request = chat.ChatRequest(
        source_turn_id="turn-vague-answer",
        session_id="session-1",
        reply_to_correlation_id=correlation.correlation_id,
        query="这个",
    )
    events = _decode([chunk async for chunk in chat._stream_graph(request)])

    assert events[1]["type"] == "correlation_status"
    assert events[1]["payload"]["status"] == ConsumeOutcome.CONSUMED.value
    assert events[3]["payload"]["action"] == RoutingAction.CLARIFY.value
    assert events[4]["type"] == "clarification_required"
    assert calls == dict.fromkeys(calls, 0)


@pytest.mark.parametrize(
    "case",
    ["missing", "wrong", "cross_session", "expired", "superseded", "already_consumed"],
)
@pytest.mark.asyncio
async def test_invalid_correlation_cases_never_reach_research(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
) -> None:
    import greenflags.api.chat as chat

    now = datetime(2026, 7, 20, 0, 0, tzinfo=UTC)
    clock = MutableClock(now)
    service = _service(tmp_path, clock=clock)
    correlation = await service.open_clarification(
        session_id="session-owner",
        source_turn_id="turn-question",
        question="subject?",
    )
    session_id = "session-owner"
    reply_id = correlation.correlation_id
    if case == "missing":
        reply_id = ""
    elif case == "wrong":
        reply_id = "missing-correlation-id"
    elif case == "cross_session":
        session_id = "session-other"
    elif case == "expired":
        clock.value = now + timedelta(minutes=31)
    elif case == "superseded":
        await service.open_clarification(
            session_id="session-owner",
            source_turn_id="turn-newer",
            question="new subject?",
        )
    elif case == "already_consumed":
        result = await service.consume(reply_id, session_id="session-owner")
        assert result.outcome is ConsumeOutcome.CONSUMED

    monkeypatch.setattr(chat, "clarification_service_factory", lambda: service, raising=False)
    monkeypatch.setattr(
        chat,
        "turn_dispatcher",
        ChatTurnDispatcher(supervisor=TurnSupervisor()),
    )
    calls = _install_research_spies(monkeypatch, chat)
    request = chat.ChatRequest(
        source_turn_id=f"turn-{case}",
        session_id=session_id,
        reply_to_correlation_id=reply_id,
        query="租房合同，重点看押金",
    )

    events = _decode([chunk async for chunk in chat._stream_graph(request)])

    decisions = [event for event in events if event["type"] == "route_decision"]
    assert decisions
    assert all(
        event["payload"]["action"] != RoutingAction.RUN_RESEARCH.value
        for event in decisions
    )
    event_types = [event["type"] for event in events]
    assert "chat_reply" in event_types
    if case != "missing":
        assert event_types[1] == "correlation_status"
        assert decisions[-1]["payload"]["action"] == RoutingAction.CLARIFY.value
        assert "clarification_required" in event_types
    assert calls == dict.fromkeys(calls, 0)
