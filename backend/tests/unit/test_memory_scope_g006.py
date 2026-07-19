"""TTD tests for G006 topic memory and durable scope transitions."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import aiosqlite
import pytest

from greenflags.routing.application import ChatTurnDispatcher
from greenflags.routing.correlations import (
    ClarificationRepository,
    ClarificationService,
    CorrelationKind,
)
from greenflags.routing.memory import TopicMemoryService, TopicResolutionStatus
from greenflags.routing.models import MemoryState, RoutingAction, SemanticIntent
from greenflags.routing.scope_transitions import (
    ScopeTransitionRepository,
    ScopeTransitionService,
    TransitionStatus,
)
from greenflags.routing.supervisor import TurnSupervisor
from greenflags.storage.research_workspace import ResearchWorkspaceStore


class StubBackend:
    def __init__(self, response: str) -> None:
        self.response = response

    async def complete(self, _prompt: str) -> str:
        return self.response


def _contextual_response() -> str:
    return json.dumps(
        {
            "semantic_intent": SemanticIntent.CONTEXTUAL_FOLLOW_UP.value,
            "confidence": 0.95,
            "candidate_subject": "押金",
            "topic_relation_hint": "same_topic",
            "explicit_research_request": False,
            "classifier_version": "g006-stub-v1",
            "diagnostics": ["g006"],
        },
        ensure_ascii=False,
    )


def _decode(chunks: list[str]) -> list[dict[str, Any]]:
    return [
        json.loads(chunk.removeprefix("data: "))
        for chunk in chunks
        if chunk != "data: [DONE]\n\n"
    ]


async def _seed_topic(
    workspace: ResearchWorkspaceStore,
    *,
    session_id: str = "session-rent",
    with_report: bool = False,
) -> tuple[str, str | None]:
    topic = await workspace.ensure_topic(
        session_id=session_id,
        query="租房合同避坑，重点看押金",
    )
    await workspace.record_message(
        session_id=session_id,
        topic_id=topic.id,
        role="user",
        content="租房合同避坑，重点看押金",
    )
    run_id = None
    if with_report:
        run_id = await workspace.create_run(
            session_id=session_id,
            topic_id=topic.id,
            query="租房合同避坑，重点看押金",
            platforms=["xhs"],
            mode="research_run",
        )
        await workspace.complete_run(
            run_id=run_id,
            report={"title": "押金避坑", "summary": "退租前确认扣费项目和退还时限。"},
        )
    return topic.id, run_id


@pytest.mark.asyncio
async def test_topic_resolution_proves_session_ownership_and_builds_memory(tmp_path: Path) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic_id, run_id = await _seed_topic(workspace, with_report=True)
    service = TopicMemoryService(workspace)

    owned = await service.resolve(session_id="session-rent", topic_id=topic_id)
    wrong_owner = await service.resolve(session_id="session-other", topic_id=topic_id)
    missing = await service.resolve(session_id="session-rent", topic_id="missing-topic")

    assert owned.status is TopicResolutionStatus.RESOLVED
    assert owned.context is not None
    assert owned.context.active_topic_id == topic_id
    assert "押金" in owned.context.active_topic_entities
    assert owned.context.recent_turns == ("租房合同避坑，重点看押金",)
    assessment = await service.assess(owned.context)
    assert assessment.state is MemoryState.SUFFICIENT
    assert run_id in assessment.selected_artifact_ids
    assert wrong_owner.status is TopicResolutionStatus.OWNER_MISMATCH
    assert wrong_owner.context is None
    assert missing.status is TopicResolutionStatus.NOT_FOUND
    assert missing.context is None


@pytest.mark.asyncio
async def test_empty_topic_memory_is_insufficient_without_unfiltered_retry(tmp_path: Path) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic_id, _ = await _seed_topic(workspace, with_report=False)
    service = TopicMemoryService(workspace)
    resolved = await service.resolve(session_id="session-rent", topic_id=topic_id)

    assert resolved.context is not None
    assessment = await service.assess(resolved.context)

    assert assessment.state is MemoryState.INSUFFICIENT
    assert assessment.selected_artifact_ids == ()
    assert service.unfiltered_retry_count == 0


@pytest.mark.asyncio
async def test_memory_sufficient_follow_up_answers_without_research(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic_id, _ = await _seed_topic(workspace, with_report=True)
    memory_service = TopicMemoryService(workspace)
    clarification_service = ClarificationService(ClarificationRepository(workspace))
    monkeypatch.setattr(chat, "topic_memory_service_factory", lambda: memory_service, raising=False)
    monkeypatch.setattr(
        chat,
        "clarification_service_factory",
        lambda: clarification_service,
    )
    monkeypatch.setattr(
        chat,
        "turn_dispatcher",
        ChatTurnDispatcher(supervisor=TurnSupervisor(backend=StubBackend(_contextual_response()))),
    )
    research_calls = 0

    def forbid_research_workspace() -> Any:
        nonlocal research_calls
        research_calls += 1
        raise AssertionError("memory answer must not create a research workspace/run")

    monkeypatch.setattr(chat, "ResearchWorkspaceStore", forbid_research_workspace)
    request = chat.ChatRequest(
        source_turn_id="turn-memory",
        session_id="session-rent",
        query="那押金呢？",
        options=chat.ChatOptions(topic_id=topic_id),
    )

    events = _decode([chunk async for chunk in chat._stream_graph(request)])

    assert events[2]["payload"]["action"] == RoutingAction.ANSWER_FROM_MEMORY.value
    assert "退租前确认扣费项目" in events[-1]["payload"]["message"]
    assert research_calls == 0


@pytest.mark.asyncio
async def test_report_qa_uses_selected_topic_report_without_research(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic_id, _ = await _seed_topic(workspace, with_report=True)
    memory_service = TopicMemoryService(workspace)
    response = json.dumps(
        {
            "semantic_intent": SemanticIntent.REPORT_QA.value,
            "confidence": 0.95,
            "candidate_subject": "押金报告",
            "topic_relation_hint": "same_topic",
            "explicit_research_request": False,
            "classifier_version": "g006-stub-v1",
            "diagnostics": ["report_qa"],
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(chat, "topic_memory_service_factory", lambda: memory_service, raising=False)
    monkeypatch.setattr(
        chat,
        "turn_dispatcher",
        ChatTurnDispatcher(supervisor=TurnSupervisor(backend=StubBackend(response))),
    )
    monkeypatch.setattr(
        chat,
        "ResearchWorkspaceStore",
        lambda: (_ for _ in ()).throw(AssertionError("report QA must not research")),
    )
    request = chat.ChatRequest(
        source_turn_id="turn-report-qa",
        session_id="session-rent",
        query="把已有结论总结成表格",
        options=chat.ChatOptions(topic_id=topic_id),
    )

    events = _decode([chunk async for chunk in chat._stream_graph(request)])

    assert events[2]["payload"]["action"] == RoutingAction.ANSWER_FROM_MEMORY.value
    assert "退租前确认扣费项目" in events[-1]["payload"]["message"]


@pytest.mark.asyncio
async def test_insufficient_memory_persists_topic_scoped_research_offer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic_id, _ = await _seed_topic(workspace, with_report=False)
    memory_service = TopicMemoryService(workspace)
    correlation_service = ClarificationService(ClarificationRepository(workspace))
    monkeypatch.setattr(chat, "topic_memory_service_factory", lambda: memory_service, raising=False)
    monkeypatch.setattr(chat, "clarification_service_factory", lambda: correlation_service)
    monkeypatch.setattr(
        chat,
        "turn_dispatcher",
        ChatTurnDispatcher(supervisor=TurnSupervisor(backend=StubBackend(_contextual_response()))),
    )
    monkeypatch.setattr(
        chat,
        "ResearchWorkspaceStore",
        lambda: (_ for _ in ()).throw(AssertionError("offer must not start research")),
    )
    request = chat.ChatRequest(
        source_turn_id="turn-offer",
        session_id="session-rent",
        query="那押金呢？",
        options=chat.ChatOptions(topic_id=topic_id),
    )

    events = _decode([chunk async for chunk in chat._stream_graph(request)])

    assert events[2]["payload"]["action"] == RoutingAction.OFFER_RESEARCH.value
    offer = next(event for event in events if event["type"] == "research_offer")
    assert offer["payload"]["correlation_kind"] == CorrelationKind.RESEARCH_OFFER.value
    assert offer["payload"]["topic_id"] == topic_id
    assert "chat_reply" == events[-1]["type"]


@pytest.mark.asyncio
async def test_exact_offer_correlation_allows_bare_expansion_only_for_owner_topic(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    class ResearchBoundaryReached(RuntimeError):
        pass

    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic_id, _ = await _seed_topic(workspace, with_report=False)
    memory_service = TopicMemoryService(workspace)
    correlation_service = ClarificationService(ClarificationRepository(workspace))
    offer = await correlation_service.open_research_offer(
        session_id="session-rent",
        topic_id=topic_id,
        source_turn_id="turn-offer",
        question="继续查吗？",
    )
    monkeypatch.setattr(chat, "topic_memory_service_factory", lambda: memory_service, raising=False)
    monkeypatch.setattr(chat, "clarification_service_factory", lambda: correlation_service)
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
        source_turn_id="turn-confirm",
        session_id="session-rent",
        reply_to_correlation_id=offer.correlation_id,
        query="继续查",
        options=chat.ChatOptions(topic_id=topic_id),
    )
    stream = chat._stream_graph(request)
    events = [json.loads((await anext(stream)).removeprefix("data: ")) for _ in range(4)]
    with pytest.raises(ResearchBoundaryReached):
        await anext(stream)

    assert events[1]["payload"]["status"] == "consumed"
    assert events[3]["payload"]["action"] == RoutingAction.RUN_RESEARCH.value


@pytest.mark.asyncio
async def test_scope_transition_replay_conflict_and_single_scope(
    tmp_path: Path,
) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    old_topic_id, _ = await _seed_topic(workspace, with_report=False)
    repository = ScopeTransitionRepository(workspace)
    service = ScopeTransitionService(repository)

    first, concurrent = await asyncio.gather(
        service.execute(
            origin_session_id="session-rent",
            source_turn_id="turn-switch",
            query="另外看看装修合同避坑",
            subject="另外看看装修合同避坑",
            old_topic_id=old_topic_id,
        ),
        service.execute(
            origin_session_id="session-rent",
            source_turn_id="turn-switch",
            query="另外看看装修合同避坑",
            subject="另外看看装修合同避坑",
            old_topic_id=old_topic_id,
        ),
    )
    replay = await service.execute(
        origin_session_id="session-rent",
        source_turn_id="turn-switch",
        query="另外看看装修合同避坑",
        subject="另外看看装修合同避坑",
        old_topic_id=old_topic_id,
    )
    conflict = await service.execute(
        origin_session_id="session-rent",
        source_turn_id="turn-switch",
        query="另外看看留学中介避坑",
        subject="另外看看留学中介避坑",
        old_topic_id=old_topic_id,
    )

    executions = [first, concurrent]
    assert sum(result.should_execute_second_action for result in executions) == 1
    assert all(result.transition.transition_id == first.transition.transition_id for result in executions)
    assert replay.replayed is True
    assert replay.should_execute_second_action is False
    assert conflict.conflict is True
    assert conflict.should_execute_second_action is False
    winner = next(result for result in executions if result.should_execute_second_action)
    assert winner.transition.status is TransitionStatus.COMPLETED
    async with aiosqlite.connect(workspace.db_path) as db:
        transition_count = (await db.execute_fetchall("SELECT COUNT(*) FROM scope_transitions"))[0][0]
        new_session_count = (
            await db.execute_fetchall(
                "SELECT COUNT(*) FROM sessions WHERE id=?",
                (first.transition.new_session_id,),
            )
        )[0][0]
    assert transition_count == 1
    assert new_session_count == 1


@pytest.mark.asyncio
async def test_scope_transition_can_resume_each_persisted_state(tmp_path: Path) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    old_topic_id, _ = await _seed_topic(workspace, with_report=False)
    repository = ScopeTransitionRepository(workspace)
    service = ScopeTransitionService(repository)

    pending = await repository.begin(
        origin_session_id="session-rent",
        source_turn_id="turn-pending",
        query="另外看看装修合同避坑",
        subject="装修合同避坑",
        old_topic_id=old_topic_id,
    )
    pending_result = await service.resume(pending.transition.transition_id)
    assert pending_result.transition.status is TransitionStatus.COMPLETED

    scope_created = await repository.begin(
        origin_session_id="session-rent",
        source_turn_id="turn-scope",
        query="另外看看医美避坑",
        subject="医美避坑",
        old_topic_id=old_topic_id,
    )
    await service.create_scope(scope_created.transition.transition_id)
    scope_result = await service.resume(scope_created.transition.transition_id)
    assert scope_result.transition.status is TransitionStatus.COMPLETED

    second = await repository.begin(
        origin_session_id="session-rent",
        source_turn_id="turn-second",
        query="另外看看留学中介避坑",
        subject="留学中介避坑",
        old_topic_id=old_topic_id,
    )
    await service.create_scope(second.transition.transition_id)
    await service.persist_second_decision(second.transition.transition_id)
    second_result = await service.resume(second.transition.transition_id)
    assert second_result.transition.status is TransitionStatus.COMPLETED

    failed = await repository.begin(
        origin_session_id="session-rent",
        source_turn_id="turn-failed",
        query="另外看看装修公司避坑",
        subject="装修公司避坑",
        old_topic_id=old_topic_id,
    )
    await repository.mark_failed(failed.transition.transition_id, "fault")
    failed_result = await service.resume(failed.transition.transition_id)
    assert failed_result.transition.status is TransitionStatus.FAILED
    assert failed_result.should_execute_second_action is False


@pytest.mark.asyncio
async def test_second_decision_handoff_cas_has_one_resume_winner(tmp_path: Path) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    old_topic_id, _ = await _seed_topic(workspace, with_report=False)
    repository = ScopeTransitionRepository(workspace)
    service = ScopeTransitionService(repository)
    begun = await repository.begin(
        origin_session_id="session-rent",
        source_turn_id="turn-cas-handoff",
        query="另外看看装修合同避坑",
        subject="装修合同避坑",
        old_topic_id=old_topic_id,
    )
    await service.create_scope(begun.transition.transition_id)
    persisted = await service.persist_second_decision(begun.transition.transition_id)
    assert persisted.updated is True
    assert persisted.transition.status is TransitionStatus.SECOND_DECISION_PERSISTED

    first, second = await asyncio.gather(
        service.resume(begun.transition.transition_id),
        service.resume(begun.transition.transition_id),
    )

    assert sum(result.should_execute_second_action for result in (first, second)) == 1
    loser = next(result for result in (first, second) if not result.should_execute_second_action)
    assert loser.replayed is True
    assert loser.cas_reloaded is True or loser.transition.status is TransitionStatus.COMPLETED


@pytest.mark.asyncio
async def test_api_scope_transition_sse_replay_conflict_and_no_old_topic_retrieval(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    class ResearchBoundaryReached(RuntimeError):
        pass

    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    old_topic_id, _ = await _seed_topic(workspace, with_report=False)
    memory_service = TopicMemoryService(workspace)
    correlation_service = ClarificationService(ClarificationRepository(workspace))
    scope_service = ScopeTransitionService(ScopeTransitionRepository(workspace))
    monkeypatch.setattr(chat, "topic_memory_service_factory", lambda: memory_service, raising=False)
    monkeypatch.setattr(chat, "clarification_service_factory", lambda: correlation_service)
    monkeypatch.setattr(chat, "scope_transition_service_factory", lambda: scope_service, raising=False)
    monkeypatch.setattr(chat, "turn_dispatcher", ChatTurnDispatcher(supervisor=TurnSupervisor()))
    monkeypatch.setattr(
        chat,
        "ResearchWorkspaceStore",
        lambda: (_ for _ in ()).throw(ResearchBoundaryReached()),
    )
    old_retrieval_calls = 0

    async def forbid_old_retrieval(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal old_retrieval_calls
        old_retrieval_calls += 1
        raise AssertionError("old-topic RAG must not run before post-scope decision")

    monkeypatch.setattr(chat, "retrieve_relevant_context", forbid_old_retrieval)
    request = chat.ChatRequest(
        source_turn_id="turn-api-switch",
        session_id="session-rent",
        query="另外看看装修合同避坑",
        options=chat.ChatOptions(topic_id=old_topic_id),
    )
    stream = chat._stream_graph(request)
    first_events = [json.loads((await anext(stream)).removeprefix("data: ")) for _ in range(5)]
    with pytest.raises(ResearchBoundaryReached):
        await anext(stream)

    assert [event["type"] for event in first_events] == [
        "turn_ack",
        "turn_classified",
        "route_decision",
        "start_new_session",
        "route_decision",
    ]
    initial = first_events[2]["payload"]
    scope_payload = first_events[3]["payload"]
    post_scope = first_events[4]["payload"]
    assert initial["action"] == RoutingAction.START_NEW_SESSION.value
    assert initial["decision_phase"] == "initial"
    assert set(scope_payload) == {
        "new_session_id",
        "new_topic_id",
        "origin_session_id",
        "transition_id",
    }
    assert scope_payload["origin_session_id"] == "session-rent"
    assert post_scope["decision_phase"] == "post_scope"
    assert post_scope["transition_id"] == scope_payload["transition_id"]
    assert post_scope["decision_id"] != initial["decision_id"]
    assert post_scope["action"] == RoutingAction.RUN_RESEARCH.value
    assert old_retrieval_calls == 0

    replay_events = _decode([chunk async for chunk in chat._stream_graph(request)])
    replay_scope = next(event for event in replay_events if event["type"] == "start_new_session")
    replay_post = [event for event in replay_events if event["type"] == "route_decision"][-1]
    assert replay_scope["payload"] == scope_payload
    assert replay_post["payload"]["decision_id"] == post_scope["decision_id"]
    assert replay_events[-1]["type"] == "chat_reply"

    conflict_request = request.model_copy(update={"query": "另外看看留学中介避坑"})
    conflict_events = _decode(
        [chunk async for chunk in chat._stream_graph(conflict_request)]
    )
    assert "turn_conflict" in [event["type"] for event in conflict_events]
    assert conflict_events[-1]["type"] == "chat_reply"
    assert old_retrieval_calls == 0

    async with aiosqlite.connect(workspace.db_path) as db:
        transition_count = (await db.execute_fetchall("SELECT COUNT(*) FROM scope_transitions"))[0][0]
        run_count = (await db.execute_fetchall("SELECT COUNT(*) FROM runs"))[0][0]
    assert transition_count == 1
    assert run_count == 0


@pytest.mark.asyncio
async def test_direct_scoped_expansion_runs_without_offer_correlation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    class ResearchBoundaryReached(RuntimeError):
        pass

    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic_id, _ = await _seed_topic(workspace, with_report=False)
    monkeypatch.setattr(
        chat,
        "topic_memory_service_factory",
        lambda: TopicMemoryService(workspace),
        raising=False,
    )
    monkeypatch.setattr(chat, "turn_dispatcher", ChatTurnDispatcher(supervisor=TurnSupervisor()))
    monkeypatch.setattr(
        chat,
        "ResearchWorkspaceStore",
        lambda: (_ for _ in ()).throw(ResearchBoundaryReached()),
    )
    request = chat.ChatRequest(
        source_turn_id="turn-direct-expansion",
        session_id="session-rent",
        query="再查更多平台的押金纠纷",
        options=chat.ChatOptions(topic_id=topic_id),
    )
    stream = chat._stream_graph(request)
    events = [json.loads((await anext(stream)).removeprefix("data: ")) for _ in range(3)]
    with pytest.raises(ResearchBoundaryReached):
        await anext(stream)

    assert events[-1]["payload"]["action"] == RoutingAction.RUN_RESEARCH.value


@pytest.mark.parametrize("case", ["wrong", "cross_topic"])
@pytest.mark.asyncio
async def test_wrong_or_cross_topic_offer_correlation_stays_safe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
) -> None:
    import greenflags.api.chat as chat

    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic_id, _ = await _seed_topic(workspace, with_report=False)
    other = await workspace.ensure_topic(
        session_id="session-rent",
        query="装修合同避坑",
    )
    memory_service = TopicMemoryService(workspace)
    correlation_service = ClarificationService(ClarificationRepository(workspace))
    offer = await correlation_service.open_research_offer(
        session_id="session-rent",
        topic_id=topic_id,
        source_turn_id="turn-offer",
        question="继续查吗？",
    )
    request_topic = other.id if case == "cross_topic" else topic_id
    reply_id = "wrong-offer-id" if case == "wrong" else offer.correlation_id
    monkeypatch.setattr(chat, "topic_memory_service_factory", lambda: memory_service, raising=False)
    monkeypatch.setattr(chat, "clarification_service_factory", lambda: correlation_service)
    monkeypatch.setattr(chat, "turn_dispatcher", ChatTurnDispatcher(supervisor=TurnSupervisor()))
    monkeypatch.setattr(
        chat,
        "ResearchWorkspaceStore",
        lambda: (_ for _ in ()).throw(AssertionError("invalid offer must not research")),
    )
    request = chat.ChatRequest(
        source_turn_id=f"turn-{case}",
        session_id="session-rent",
        reply_to_correlation_id=reply_id,
        query="继续查",
        options=chat.ChatOptions(topic_id=request_topic),
    )

    events = _decode([chunk async for chunk in chat._stream_graph(request)])

    decisions = [event for event in events if event["type"] == "route_decision"]
    assert decisions[-1]["payload"]["action"] == RoutingAction.OFFER_RESEARCH.value
    assert "research_offer" in [event["type"] for event in events]
    assert events[-1]["type"] == "chat_reply"


@pytest.mark.asyncio
async def test_client_topic_owner_mismatch_fails_closed_before_research(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic_id, _ = await _seed_topic(workspace, with_report=True)
    memory_service = TopicMemoryService(workspace)
    correlation_service = ClarificationService(ClarificationRepository(workspace))
    monkeypatch.setattr(chat, "topic_memory_service_factory", lambda: memory_service, raising=False)
    monkeypatch.setattr(chat, "clarification_service_factory", lambda: correlation_service)
    monkeypatch.setattr(chat, "turn_dispatcher", ChatTurnDispatcher(supervisor=TurnSupervisor()))
    monkeypatch.setattr(
        chat,
        "ResearchWorkspaceStore",
        lambda: (_ for _ in ()).throw(AssertionError("owner mismatch must not research")),
    )
    request = chat.ChatRequest(
        source_turn_id="turn-owner-mismatch",
        session_id="session-other",
        query="再查更多平台的押金纠纷",
        options=chat.ChatOptions(topic_id=topic_id),
    )

    events = _decode([chunk async for chunk in chat._stream_graph(request)])

    assert events[2]["payload"]["action"] == RoutingAction.CLARIFY.value
    assert "clarification_required" in [event["type"] for event in events]
    assert events[-1]["type"] == "chat_reply"
