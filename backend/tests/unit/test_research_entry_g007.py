"""TTD tests for G007 research grants, facade, dispatch, and graph boundary."""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path

import aiosqlite
import pytest

from greenflags.agents.graph import build_graph, graph_invoke_config
from greenflags.routing.models import (
    PolicyInput,
    ResolvedContext,
    RoutingAction,
    SemanticIntent,
    TopicRelation,
    TurnClassification,
)
from greenflags.routing.policy import RoutingPolicy
from greenflags.routing.research_entry import (
    AuthorizedResearchCommand,
    ChatPolicyGrant,
    ChatPolicyGrantFactory,
    DispatchStatus,
    ExplicitInvocationGrantFactory,
    GrantValidationError,
    ResearchEntryFacade,
    ResearchEntryRepository,
)
from greenflags.storage.research_workspace import ResearchWorkspaceStore


def _research_decision(*, session_id: str = "session-1", topic_id: str = "topic-1"):
    context = ResolvedContext(
        session_id=session_id,
        active_topic_id=topic_id,
        active_topic_subject="租房押金",
        topic_ownership_validated=True,
    )
    classification = TurnClassification(
        semantic_intent=SemanticIntent.PITFALL_RESEARCH,
        confidence=1.0,
        candidate_subject="租房押金",
        topic_relation_hint=TopicRelation.SAME_TOPIC,
        explicit_research_request=True,
        classifier_version="g007-test-v1",
    )
    return RoutingPolicy().decide(PolicyInput(classification=classification, context=context))


async def _persist_research_decision(repository: ResearchEntryRepository):
    decision = _research_decision()
    await repository.persist_route_decision(
        decision=decision,
        origin_session_id="session-1",
        source_turn_id="turn-1",
        decision_phase="initial",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        correlation_id=None,
        correlation_status=None,
    )
    return decision


@pytest.mark.asyncio
async def test_chat_grant_reloads_persisted_research_decision_and_builds_sealed_command(
    tmp_path: Path,
) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = await _persist_research_decision(repository)
    factory = ChatPolicyGrantFactory(repository)
    facade = ResearchEntryFacade(repository)

    grant = await factory.issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-1",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    command = await facade.prepare_chat(grant)

    assert command.session_id == "session-1"
    assert command.topic_id == "topic-1"
    assert command.concrete_subject == "租房押金"
    assert command.run_id
    assert command.entrypoint == "chat"


@pytest.mark.parametrize(
    "mismatch",
    ["session", "topic", "subject", "router", "source", "correlation"],
)
@pytest.mark.asyncio
async def test_chat_grant_factory_rejects_any_decision_mismatch(
    tmp_path: Path,
    mismatch: str,
) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = await _persist_research_decision(repository)
    values = {
        "decision_id": decision.decision_id,
        "origin_session_id": "session-1",
        "source_turn_id": "turn-1",
        "selected_session_id": "session-1",
        "selected_topic_id": "topic-1",
        "concrete_subject": "租房押金",
        "router_version": decision.router_version,
        "correlation_id": None,
    }
    key = {
        "session": "selected_session_id",
        "topic": "selected_topic_id",
        "subject": "concrete_subject",
        "router": "router_version",
        "source": "source_turn_id",
        "correlation": "correlation_id",
    }[mismatch]
    values[key] = "mismatch"

    with pytest.raises(GrantValidationError):
        await ChatPolicyGrantFactory(repository).issue(**values)


@pytest.mark.asyncio
async def test_forged_nonexistent_and_wrong_entrypoint_grants_fail_before_command(
    tmp_path: Path,
) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    facade = ResearchEntryFacade(repository)
    decision = await _persist_research_decision(repository)
    forged = ChatPolicyGrant(
        grant_id="forged",
        opaque_token="forged-token",
        decision_id=decision.decision_id,
        entrypoint="chat",
    )

    with pytest.raises(GrantValidationError):
        await facade.prepare_chat(forged)
    with pytest.raises(GrantValidationError):
        await facade.prepare_explicit(forged)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_nonresearch_and_unconsumed_correlation_decisions_cannot_issue_grants(
    tmp_path: Path,
) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    research = _research_decision()
    nonresearch = research.model_copy(update={"action": RoutingAction.CLARIFY})
    await repository.persist_route_decision(
        decision=nonresearch,
        origin_session_id="session-1",
        source_turn_id="turn-safe",
        decision_phase="initial",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        correlation_id=None,
        correlation_status=None,
    )
    factory = ChatPolicyGrantFactory(repository)
    with pytest.raises(GrantValidationError):
        await factory.issue(
            decision_id=nonresearch.decision_id,
            origin_session_id="session-1",
            source_turn_id="turn-safe",
            selected_session_id="session-1",
            selected_topic_id="topic-1",
            concrete_subject="租房押金",
            router_version=nonresearch.router_version,
            correlation_id=None,
        )

    await repository.persist_route_decision(
        decision=research,
        origin_session_id="session-1",
        source_turn_id="turn-correlation",
        decision_phase="initial",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        correlation_id="offer-open",
        correlation_status="open",
    )
    with pytest.raises(GrantValidationError):
        await factory.issue(
            decision_id=research.decision_id,
            origin_session_id="session-1",
            source_turn_id="turn-correlation",
            selected_session_id="session-1",
            selected_topic_id="topic-1",
            concrete_subject="租房押金",
            router_version=research.router_version,
            correlation_id="offer-open",
        )


@pytest.mark.asyncio
async def test_explicit_grants_require_cli_or_eval_scope_and_wrong_entrypoint_fails(
    tmp_path: Path,
) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    factory = ExplicitInvocationGrantFactory(repository)
    facade = ResearchEntryFacade(repository)

    with pytest.raises(GrantValidationError):
        await factory.issue(
            caller="api",
            invocation_id="invoke-1",
            concrete_subject="租房押金",
            session_id="cli",
            topic_id="cli-topic",
            scope="cli:ask",
        )
    grant = await factory.issue(
        caller="cli",
        invocation_id="invoke-1",
        concrete_subject="租房押金",
        session_id="cli",
        topic_id="cli-topic",
        scope="cli:ask",
    )
    command = await facade.prepare_explicit(grant)
    assert command.entrypoint == "cli"
    with pytest.raises(GrantValidationError):
        await facade.prepare_chat(grant)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_dispatch_binding_is_immutable_and_concurrent_claim_has_one_winner(
    tmp_path: Path,
) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = await _persist_research_decision(repository)
    grant = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-1",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    facade = ResearchEntryFacade(repository)
    first_command = await facade.prepare_chat(grant)
    second_command = await facade.prepare_chat(grant)
    assert first_command.run_id == second_command.run_id

    first, second = await asyncio.gather(
        facade.claim(first_command),
        facade.claim(second_command),
    )
    assert sum(result.claimed for result in (first, second)) == 1
    assert all(result.dispatch.run_id == first_command.run_id for result in (first, second))
    assert all(result.dispatch.status is DispatchStatus.DISPATCHING for result in (first, second))


@pytest.mark.asyncio
async def test_uncertain_or_dispatching_retry_never_reclaims(tmp_path: Path) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = await _persist_research_decision(repository)
    grant = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-1",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    facade = ResearchEntryFacade(repository)
    command = await facade.prepare_chat(grant)
    assert (await facade.claim(command)).claimed is True
    assert (await facade.claim(command)).claimed is False
    await facade.mark_uncertain(command, "interrupted")
    retry = await facade.claim(command)
    assert retry.claimed is False
    assert retry.dispatch.status is DispatchStatus.UNCERTAIN
    assert retry.dispatch.run_id == command.run_id


@pytest.mark.asyncio
async def test_completed_dispatch_never_reclaims(tmp_path: Path) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = await _persist_research_decision(repository)
    grant = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-1",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    facade = ResearchEntryFacade(repository)
    command = await facade.prepare_chat(grant)
    assert (await facade.claim(command)).claimed is True
    await facade.mark_completed(command)
    retry = await facade.claim(command)
    assert retry.claimed is False
    assert retry.dispatch.status is DispatchStatus.COMPLETED


@pytest.mark.asyncio
async def test_auth_required_dispatch_is_terminal_and_never_reclaims(tmp_path: Path) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = await _persist_research_decision(repository)
    grant = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-1",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    facade = ResearchEntryFacade(repository)
    command = await facade.prepare_chat(grant)
    assert (await facade.claim(command)).claimed is True

    await facade.mark_auth_required(command, "platform rejected credentials")
    retry = await facade.claim(command)

    assert retry.claimed is False
    assert retry.dispatch.status is DispatchStatus.AUTH_REQUIRED
    assert retry.dispatch.run_id == command.run_id


@pytest.mark.asyncio
async def test_dispatch_terminal_transition_has_one_cas_winner(tmp_path: Path) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = await _persist_research_decision(repository)
    grant = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-1",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    facade = ResearchEntryFacade(repository)
    command = await facade.prepare_chat(grant)
    assert (await facade.claim(command)).claimed is True

    completed, uncertain = await asyncio.gather(
        facade.mark_completed(command),
        facade.mark_uncertain(command, "concurrent terminal contender"),
        return_exceptions=True,
    )
    outcomes = (completed, uncertain)
    assert sum(not isinstance(item, Exception) for item in outcomes) == 1
    assert sum(isinstance(item, GrantValidationError) for item in outcomes) == 1


@pytest.mark.asyncio
async def test_graph_requires_sealed_command_and_uses_research_run_thread(tmp_path: Path) -> None:
    with pytest.raises((TypeError, GrantValidationError)):
        build_graph()  # type: ignore[call-arg]
    with pytest.raises((TypeError, GrantValidationError)):
        graph_invoke_config("raw-run-id")  # type: ignore[arg-type]
    with pytest.raises((TypeError, GrantValidationError)):
        AuthorizedResearchCommand(
            run_id="run",
            session_id="session",
            topic_id="topic",
            concrete_subject="subject",
            entrypoint="chat",
        )

    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = await _persist_research_decision(repository)
    grant = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-1",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    command = await ResearchEntryFacade(repository).prepare_chat(grant)
    graph = build_graph(command)
    assert graph is not None
    graph_view = graph.get_graph()
    assert "clarifier" not in graph_view.nodes
    assert "planner" in graph_view.nodes
    assert any(
        edge.source == "__start__" and edge.target == "planner"
        for edge in graph_view.edges
    )
    assert graph_invoke_config(command) == {
        "configurable": {"thread_id": f"research:{command.run_id}"}
    }

    missing_subject = await ResearchEntryFacade(repository).prepare_chat(grant)
    object.__setattr__(missing_subject, "concrete_subject", "")
    with pytest.raises(GrantValidationError):
        build_graph(missing_subject)

    missing_run = await ResearchEntryFacade(repository).prepare_chat(grant)
    object.__setattr__(missing_run, "run_id", "")
    with pytest.raises(GrantValidationError):
        graph_invoke_config(missing_run)


@pytest.mark.asyncio
async def test_api_exception_after_single_claim_marks_uncertain_and_retry_never_reenters_graph(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat

    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    repository = ResearchEntryRepository(workspace)
    components = (
        repository,
        ChatPolicyGrantFactory(repository),
        ExplicitInvocationGrantFactory(repository),
        ResearchEntryFacade(repository),
    )
    monkeypatch.setattr(chat, "research_entry_components_factory", lambda: components, raising=False)
    monkeypatch.setattr(chat, "ResearchWorkspaceStore", lambda: workspace)

    async def no_cache(*_args, **_kwargs):
        return None

    async def no_retrieval(*_args, **_kwargs):
        return [], [], []

    async def allow_auth(*_args, **_kwargs):
        return []

    async def noop():
        return None

    monkeypatch.setattr(chat, "get_cached_report", no_cache)
    monkeypatch.setattr(chat, "retrieve_relevant_context", no_retrieval)
    monkeypatch.setattr(chat, "check_platform_readiness", allow_auth)
    monkeypatch.setattr(chat, "close_redis", noop)
    graph_entries = 0

    class FailingGraph:
        async def astream_events(self, *_args, **_kwargs):
            if False:
                yield None
            raise RuntimeError("graph interrupted after claim")

    def fake_build_graph(_command):
        nonlocal graph_entries
        graph_entries += 1
        return FailingGraph()

    monkeypatch.setattr(chat, "build_graph", fake_build_graph)
    request = chat.ChatRequest(
        source_turn_id="turn-api-g007",
        session_id="session-api-g007",
        query="租房合同避坑，重点看押金",
        options=chat.ChatOptions(platforms=["xhs"]),
    )
    first = [chunk async for chunk in chat._stream_graph(request)]
    first_events = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in first
        if chunk != "data: [DONE]\n\n"
    ]
    assert not any(
        event["type"] == "agent_start"
        and event["payload"].get("name") == "clarifier"
        for event in first_events
    )
    decision_id = next(
        event["payload"]["decision_id"]
        for event in first_events
        if event["type"] == "route_decision"
    )
    decision = await repository.decision_by_identity(
        request.session_id,
        request.source_turn_id,
        "initial",
    )
    assert decision is not None
    assert decision["decision_id"] == decision_id
    dispatch = await repository.dispatch(str(decision["route_key"]))
    assert dispatch is not None
    assert dispatch.status is DispatchStatus.UNCERTAIN
    assert graph_entries == 1

    second = [chunk async for chunk in chat._stream_graph(request)]
    second_events = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in second
        if chunk != "data: [DONE]\n\n"
    ]
    assert [event["event_id"] for event in second_events] == [
        event["event_id"] for event in first_events
    ]
    assert second_events[-1]["type"] == "error"
    assert graph_entries == 1
    rebound = await repository.dispatch(str(decision["route_key"]))
    assert rebound is not None
    assert rebound.run_id == dispatch.run_id


def test_api_cli_eval_source_use_their_facade_entrypoints() -> None:
    import greenflags.__main__ as cli_module
    import greenflags.api.chat as chat_module
    import greenflags.eval.runner as eval_module

    chat_source = inspect.getsource(chat_module._stream_graph)
    cli_source = inspect.getsource(cli_module._ask)
    eval_source = inspect.getsource(eval_module.run_dataset)

    assert "chat_grant_factory.issue" in chat_source
    assert "decision_phase=decision_phase" in chat_source
    assert "if concrete_subject is None" in chat_source
    assert "research_facade.prepare_chat" in chat_source
    assert "explicit_grant_factory.issue" in cli_source
    assert 'caller="cli"' in cli_source
    assert "research_facade.prepare_explicit" in cli_source
    assert "build_graph(research_command)" in cli_source
    assert "explicit_grant_factory.issue" in eval_source
    assert 'caller="eval"' in eval_source
    assert "research_facade.prepare_explicit" in eval_source
    assert "build_graph(research_command)" in eval_source
    assert "build_graph(research_command)" in chat_source
    assert "include_clarifier" not in chat_source
    assert "include_clarifier" not in cli_source
    assert "include_clarifier" not in eval_source
    assert '"clarifier"' not in chat_source
    assert chat_source.rindex("_complete_workspace_run(") < chat_source.rindex(
        "mark_completed(research_command)"
    )


@pytest.mark.asyncio
async def test_route_identity_is_source_and_phase_not_global_decision_id(tmp_path: Path) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = _research_decision()
    for source_turn_id in ("turn-a", "turn-b"):
        await repository.persist_route_decision(
            decision=decision,
            origin_session_id="session-1",
            source_turn_id=source_turn_id,
            decision_phase="initial",
            selected_session_id="session-1",
            selected_topic_id="topic-1",
            concrete_subject="租房押金",
            correlation_id=None,
            correlation_status=None,
        )
    first = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-a",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    second = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-b",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    facade = ResearchEntryFacade(repository)
    first_command = await facade.prepare_chat(first)
    second_command = await facade.prepare_chat(second)
    assert first_command.decision_key != second_command.decision_key
    assert first_command.run_id != second_command.run_id


@pytest.mark.asyncio
async def test_forged_new_command_and_tampered_issuance_are_rejected(tmp_path: Path) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = await _persist_research_decision(repository)
    grant = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-1",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    forged = object.__new__(AuthorizedResearchCommand)
    object.__setattr__(forged, "_seal", True)
    with pytest.raises(GrantValidationError):
        await ResearchEntryFacade(repository).claim(forged)

    async with aiosqlite.connect(repository.workspace.db_path) as db:
        await db.execute(
            "UPDATE research_grant_issuance SET session_id='tampered' WHERE grant_id=?",
            (grant.grant_id,),
        )
        await db.commit()
    with pytest.raises(GrantValidationError):
        await ResearchEntryFacade(repository).prepare_chat(grant)


@pytest.mark.asyncio
async def test_authorized_command_is_structurally_immutable(tmp_path: Path) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = await _persist_research_decision(repository)
    grant = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        origin_session_id="session-1",
        source_turn_id="turn-1",
        selected_session_id="session-1",
        selected_topic_id="topic-1",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    command = await ResearchEntryFacade(repository).prepare_chat(grant)

    with pytest.raises(AttributeError):
        command.run_id = "forged-run"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        command.decision_key = "forged-decision"  # type: ignore[misc]


@pytest.mark.asyncio
async def test_post_scope_chat_grant_uses_persisted_decision_phase(tmp_path: Path) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = _research_decision()
    await repository.persist_route_decision(
        decision=decision,
        origin_session_id="session-1",
        source_turn_id="turn-scope",
        decision_phase="post_scope",
        selected_session_id="session-new",
        selected_topic_id="topic-new",
        concrete_subject="租房押金",
        correlation_id=None,
        correlation_status=None,
    )

    grant = await ChatPolicyGrantFactory(repository).issue(
        decision_id=decision.decision_id,
        decision_phase="post_scope",
        origin_session_id="session-1",
        source_turn_id="turn-scope",
        selected_session_id="session-new",
        selected_topic_id="topic-new",
        concrete_subject="租房押金",
        router_version=decision.router_version,
        correlation_id=None,
    )
    command = await ResearchEntryFacade(repository).prepare_chat(grant)

    assert command.scope == "post_scope"
    assert command.session_id == "session-new"


@pytest.mark.asyncio
async def test_raw_query_cannot_replace_missing_authorized_subject(tmp_path: Path) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    decision = _research_decision().model_copy(update={"selected_subject": None})

    with pytest.raises(GrantValidationError):
        await repository.persist_route_decision(
            decision=decision,
            origin_session_id="session-1",
            source_turn_id="turn-missing-subject",
            decision_phase="initial",
            selected_session_id="session-1",
            selected_topic_id="topic-1",
            concrete_subject="帮我看看这个",
            correlation_id=None,
            correlation_status=None,
        )


@pytest.mark.asyncio
async def test_explicit_run_id_creation_is_idempotent_and_immutable(tmp_path: Path) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic = await workspace.ensure_topic(session_id="session-1", query="租房避坑")
    first = await workspace.create_run(
        session_id="session-1",
        topic_id=topic.id,
        query="租房避坑",
        platforms=["xhs"],
        mode="research_run",
        run_id="run-fixed",
    )
    second = await workspace.create_run(
        session_id="session-1",
        topic_id=topic.id,
        query="租房避坑",
        platforms=["xhs"],
        mode="research_run",
        run_id="run-fixed",
    )
    assert first == second == "run-fixed"
    with pytest.raises(ValueError):
        await workspace.create_run(
            session_id="session-1",
            topic_id=topic.id,
            query="different",
            platforms=["xhs"],
            mode="research_run",
            run_id="run-fixed",
        )


@pytest.mark.asyncio
async def test_explicit_invocation_retry_reuses_binding_and_rejects_scope_drift(
    tmp_path: Path,
) -> None:
    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    )
    factory = ExplicitInvocationGrantFactory(repository)
    facade = ResearchEntryFacade(repository)
    first = await factory.issue(
        caller="cli",
        invocation_id="invocation-1",
        concrete_subject="租房押金",
        session_id="cli",
        topic_id="cli-topic",
        scope="cli:ask",
    )
    retry = await factory.issue(
        caller="cli",
        invocation_id="invocation-1",
        concrete_subject="租房押金",
        session_id="cli",
        topic_id="cli-topic",
        scope="cli:ask",
    )

    first_command = await facade.prepare_explicit(first)
    retry_command = await facade.prepare_explicit(retry)
    assert first_command.decision_key == retry_command.decision_key
    assert first_command.run_id == retry_command.run_id

    with pytest.raises(GrantValidationError):
        await factory.issue(
            caller="cli",
            invocation_id="invocation-1",
            concrete_subject="changed subject",
            session_id="cli",
            topic_id="cli-topic",
            scope="cli:ask",
        )

    async with aiosqlite.connect(repository.workspace.db_path) as db:
        await db.execute(
            "UPDATE research_grant_issuance SET scope='tampered' WHERE grant_id=?",
            (retry.grant_id,),
        )
        await db.commit()
    with pytest.raises(GrantValidationError):
        await facade.prepare_explicit(retry)
