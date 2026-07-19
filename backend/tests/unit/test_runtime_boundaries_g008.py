"""TTD contracts for G008 persistence, trace, cache, and health boundaries."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from greenflags.api.health import runtime_diagnostics
from greenflags.api.health import settings as health_settings
from greenflags.api.trace import TraceStream, emit_graph_trace_events
from greenflags.config import Settings
from greenflags.routing.policy import ROUTER_VERSION
from greenflags.storage.qdrant_client import search_successful_plans, search_topic_evidence
from greenflags.storage.redis_client import _cache_key
from greenflags.storage.research_workspace import (
    ResearchWorkspaceStore,
    WorkspaceConfigurationError,
    validate_configured_workspace,
    validate_workspace_database,
    workspace_candidate_diagnostics,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
REPO_WORKSPACE_CANDIDATES = (
    REPO_ROOT / "greenflags-workspace.sqlite3",
    REPO_ROOT / "data" / "greenflags-workspace.sqlite3",
    REPO_ROOT / "backend" / "data" / "greenflags-workspace.sqlite3",
)


def _selected_workspace() -> Path:
    return Path(health_settings.workspace_db_path).expanduser().resolve()


def test_workspace_setting_requires_explicit_absolute_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = Settings(_env_file=None, WORKSPACE_DB_PATH="")
    assert missing.workspace_db_path == ""
    monkeypatch.setattr(
        "greenflags.storage.research_workspace.get_settings",
        lambda: missing,
    )
    with pytest.raises(WorkspaceConfigurationError, match="WORKSPACE_DB_PATH is required"):
        ResearchWorkspaceStore()
    with pytest.raises(ValidationError, match="absolute"):
        Settings(_env_file=None, WORKSPACE_DB_PATH="./relative.sqlite3")

    settings = Settings(
        _env_file=None,
        WORKSPACE_DB_PATH=str(_selected_workspace()),
        SQLITE_PATH="./data/greenflags.db",
    )
    assert Path(settings.workspace_db_path) == _selected_workspace()
    assert Path(settings.sqlite_path) != _selected_workspace()


def test_selected_workspace_is_valid_without_modifying_other_candidates() -> None:
    selected = _selected_workspace()
    observed_paths = tuple(dict.fromkeys((*REPO_WORKSPACE_CANDIDATES, selected)))
    before = [
        (path.exists(), path.stat().st_size if path.exists() else None)
        for path in observed_paths
    ]

    diagnostic = validate_workspace_database(selected)

    after = [
        (path.exists(), path.stat().st_size if path.exists() else None)
        for path in observed_paths
    ]
    assert diagnostic.schema == "workspace-v0-inferred"
    assert diagnostic.path == selected
    assert diagnostic.session_count >= 0
    assert diagnostic.foreign_key_violations == ()
    assert after == before


def test_candidate_diagnostics_are_repo_relative_and_preserve_all_files() -> None:
    before = [
        (path.exists(), path.stat().st_size if path.exists() else None)
        for path in REPO_WORKSPACE_CANDIDATES
    ]
    diagnostics = workspace_candidate_diagnostics()
    by_path = {Path(item["path"]): item for item in diagnostics}
    assert set(by_path) == set(REPO_WORKSPACE_CANDIDATES)
    for path, item in by_path.items():
        try:
            expected = validate_workspace_database(path)
        except WorkspaceConfigurationError:
            assert item["status"] == "invalid"
        else:
            assert item["status"] == "valid"
            assert item["schema"] == expected.schema
            assert item["session_count"] == expected.session_count
    after = [
        (path.exists(), path.stat().st_size if path.exists() else None)
        for path in REPO_WORKSPACE_CANDIDATES
    ]
    assert after == before


def test_legacy_or_empty_database_is_rejected_without_mutation(tmp_path: Path) -> None:
    legacy = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(legacy) as db:
        db.execute("CREATE TABLE eval_runs(id TEXT PRIMARY KEY)")
    before = legacy.read_bytes()

    with pytest.raises(WorkspaceConfigurationError, match="workspace schema"):
        validate_workspace_database(legacy)

    assert legacy.read_bytes() == before
    with pytest.raises(WorkspaceConfigurationError, match="Known candidates"):
        validate_configured_workspace(legacy)


@pytest.mark.asyncio
async def test_workspace_connections_enable_foreign_keys_and_reject_cross_session_topics(
    tmp_path: Path,
) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    first = await store.ensure_topic(
        session_id="session-a",
        topic_id="topic-a",
        query="租房押金避坑",
    )
    await store.ensure_topic(
        session_id="session-b",
        topic_id="topic-b",
        query="装修合同避坑",
    )

    async with store.connect() as db:
        enabled = await db.execute_fetchall("PRAGMA foreign_keys")
        violations = await db.execute_fetchall("PRAGMA foreign_key_check")
    assert enabled == [(1,)]
    assert violations == []

    with pytest.raises(ValueError, match="does not belong"):
        await store.ensure_topic(
            session_id="session-b",
            topic_id=first.id,
            query="试图接管主题",
        )
    with pytest.raises(ValueError, match="does not belong"):
        await store.build_context(session_id="session-b", topic_id=first.id)


def test_explicit_test_store_does_not_require_process_workspace_settings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def unavailable_settings():
        raise RuntimeError("CI has no .env")

    monkeypatch.setattr(
        "greenflags.storage.research_workspace.get_settings",
        unavailable_settings,
    )
    assert ResearchWorkspaceStore(tmp_path / "workspace.sqlite3").db_path.is_absolute()
    with pytest.raises(RuntimeError, match="CI has no .env"):
        ResearchWorkspaceStore()


def test_workspace_repositories_use_fk_enabled_shared_connections() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    for relative in (
        "backend/src/greenflags/routing/correlations.py",
        "backend/src/greenflags/routing/memory.py",
        "backend/src/greenflags/routing/scope_transitions.py",
        "backend/src/greenflags/routing/research_entry.py",
    ):
        source = (repo_root / relative).read_text()
        assert "aiosqlite.connect(self.workspace.db_path)" not in source
        assert "self.workspace.connect()" in source


def test_report_cache_key_is_scoped_to_session_topic_subject_and_router() -> None:
    common = {
        "query": "押金还有什么坑",
        "platforms": ["xhs"],
        "session_id": "session-a",
        "topic_id": "topic-a",
        "subject": "租房押金",
        "router_version": ROUTER_VERSION,
    }
    baseline = _cache_key(**common)
    for field, value in (
        ("session_id", "session-b"),
        ("topic_id", "topic-b"),
        ("subject", "装修合同"),
        ("router_version", "routing-policy-v2"),
    ):
        changed = dict(common)
        changed[field] = value
        assert _cache_key(**changed) != baseline


@pytest.mark.asyncio
async def test_topic_retrieval_fails_closed_without_topic_scope() -> None:
    with pytest.raises(ValueError, match="topic_id"):
        await search_topic_evidence([0.1, 0.2], topic_id="")
    with pytest.raises(ValueError, match="topic_id"):
        await search_successful_plans([0.1, 0.2], topic_id="")


def test_trace_stream_ids_are_deterministic_scoped_and_deduplicated() -> None:
    first = TraceStream(origin_session_id="session-a", source_turn_id="same-turn")
    other_session = TraceStream(origin_session_id="session-b", source_turn_id="same-turn")
    first_ack = json.loads(first.emit("turn_ack", {"ok": True}).removeprefix("data: "))
    other_ack = json.loads(
        other_session.emit("turn_ack", {"ok": True}).removeprefix("data: ")
    )
    assert first_ack["event_id"] != other_ack["event_id"]
    assert first_ack["sequence"] == other_ack["sequence"] == 1
    assert first_ack["decision_id"] is None
    assert first_ack["run_id"] is None
    assert first_ack["producer"] == "api"
    assert first_ack["node"] is None
    assert first_ack["iteration"] == 0
    assert first_ack["timestamp"].endswith("+00:00")

    first.bind_decision("decision-1", phase="initial")
    first.bind_run("run-1")
    event = first.emit(
        "tool_result",
        {"posts": 2},
        producer="graph",
        node="searcher",
        iteration=0,
        local_ordinal=3,
    )
    duplicate = first.emit(
        "tool_result",
        {"posts": 2},
        producer="graph",
        node="searcher",
        iteration=0,
        local_ordinal=3,
    )
    assert event is not None
    assert duplicate is None
    decoded = json.loads(event.removeprefix("data: "))
    assert decoded["sequence"] == 2
    assert first.duplicate_count == 1

    replay = TraceStream(origin_session_id="session-a", source_turn_id="same-turn")
    replay_ack = json.loads(replay.emit("turn_ack", {"ok": True}).removeprefix("data: "))
    replay.bind_decision("decision-1", phase="initial")
    replay.bind_run("run-1")
    replay_event = replay.emit(
        "tool_result",
        {"posts": 2},
        producer="graph",
        node="searcher",
        iteration=0,
        local_ordinal=3,
    )
    assert replay_event is not None
    replay_decoded = json.loads(replay_event.removeprefix("data: "))
    assert replay_ack["event_id"] == first_ack["event_id"]
    assert replay_decoded["event_id"] == decoded["event_id"]
    assert set(decoded) == {
        "event_id",
        "sequence",
        "decision_id",
        "run_id",
        "producer",
        "node",
        "iteration",
        "timestamp",
        "type",
        "payload",
    }
    assert decoded["decision_id"] == "decision-1"
    assert decoded["run_id"] == "run-1"
    assert decoded["producer"] == "graph"
    assert decoded["node"] == "searcher"
    assert decoded["iteration"] == 0


def test_graph_trace_adapter_suppresses_accumulated_local_events() -> None:
    stream = TraceStream(origin_session_id="session-a", source_turn_id="turn-a")
    stream.bind_decision("decision-a", phase="initial")
    stream.bind_run("run-a")
    accumulated = [
        {"type": "tool_result", "payload": {"posts": 1}},
        {"type": "tool_result", "payload": {"posts": 2}},
    ]
    first = emit_graph_trace_events(
        stream,
        node="searcher",
        iteration=0,
        events=accumulated,
    )
    replay = emit_graph_trace_events(
        stream,
        node="searcher",
        iteration=0,
        events=accumulated,
    )
    assert len(first) == 2
    assert replay == []
    assert stream.duplicate_count == 2


def test_graph_trace_adapter_emits_only_cross_node_cumulative_delta() -> None:
    stream = TraceStream(origin_session_id="session-a", source_turn_id="turn-a")
    stream.bind_decision("decision-a", phase="initial")
    stream.bind_run("run-a")
    first_event = {"type": "plan", "payload": {"keywords": ["押金"]}}
    second_event = {"type": "tool_result", "payload": {"posts": 2}}

    planner = emit_graph_trace_events(
        stream,
        node="planner",
        iteration=0,
        events=[first_event],
    )
    searcher = emit_graph_trace_events(
        stream,
        node="searcher",
        iteration=0,
        events=[first_event, second_event],
    )

    assert len(planner) == 1
    assert len(searcher) == 1
    decoded = json.loads(searcher[0].removeprefix("data: "))
    assert decoded["type"] == "tool_result"
    assert decoded["node"] == "searcher"


@pytest.mark.asyncio
async def test_chat_api_uses_stable_trace_envelope_on_same_scope_replay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import greenflags.api.chat as chat
    from greenflags.routing.turn_envelopes import TurnEnvelopeRepository

    async def noop() -> None:
        return None

    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    monkeypatch.setattr(chat, "ResearchWorkspaceStore", lambda: workspace)
    monkeypatch.setattr(
        chat,
        "turn_envelope_repository_factory",
        lambda: TurnEnvelopeRepository(workspace),
    )
    monkeypatch.setattr(chat, "close_redis", noop)
    request = chat.ChatRequest(
        session_id="trace-session",
        source_turn_id="trace-turn",
        query="请告诉我怎么使用green flag",
    )
    first_chunks = [chunk async for chunk in chat._stream_graph(request)]
    replay_chunks = [chunk async for chunk in chat._stream_graph(request)]
    first = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in first_chunks
        if chunk != "data: [DONE]\n\n"
    ]
    replay = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in replay_chunks
        if chunk != "data: [DONE]\n\n"
    ]
    assert [event["event_id"] for event in first] == [
        event["event_id"] for event in replay
    ]
    assert [event["sequence"] for event in first] == list(range(1, len(first) + 1))
    assert len({event["event_id"] for event in first}) == len(first)


def test_health_diagnostics_expose_loaded_build_and_router_identity() -> None:
    diagnostic = runtime_diagnostics()
    assert diagnostic["loaded_at"].endswith("+00:00")
    assert diagnostic["build_id"]
    assert diagnostic["router_version"] == ROUTER_VERSION
    assert diagnostic["workspace"]["path"] == str(_selected_workspace())
    assert diagnostic["workspace"]["schema"] == "workspace-v0-inferred"
