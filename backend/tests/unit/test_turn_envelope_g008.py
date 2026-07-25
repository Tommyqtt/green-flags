"""TTD contracts for durable turn identity and reserved control persistence."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from greenflags.api import chat
from greenflags.routing.memory import TopicMemoryService, TopicResolutionStatus
from greenflags.routing.turn_envelopes import (
    TurnDefaults,
    TurnEnvelopeRepository,
    canonicalize_turn_payload,
)
from greenflags.storage.research_workspace import (
    CONTROL_TOPIC_INTENT,
    ResearchWorkspaceStore,
)


def _payload(**updates):
    payload = {
        "session_id": "session-1",
        "source_turn_id": "turn-1",
        "query": "  租房押金避坑  ",
    }
    payload.update(updates)
    return payload


def test_turn_fingerprint_materializes_defaults_and_normalizes_unicode() -> None:
    defaults = TurnDefaults(platforms=("xhs", "zhihu"), max_iterations=2, deep_mode=False)
    canonical, encoded, fingerprint = canonicalize_turn_payload(
        _payload(
            query="  " + unicodedata.normalize("NFD", "签证") + "  ",
            options={"platforms": [" ZHIHU ", "", "xhs", "XHS"]},
        ),
        defaults=defaults,
    )
    assert canonical == {
        "schema": "turn-fp-v1",
        "query": "签证",
        "origin_session_id": "session-1",
        "origin_topic_id": None,
        "reply_to_correlation_id": None,
        "platforms": ["xhs", "zhihu"],
        "max_iterations": 2,
        "deep_mode": False,
        "approval": None,
    }
    assert encoded == json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert len(fingerprint) == 64 and fingerprint == fingerprint.lower()


@pytest.mark.asyncio
async def test_turn_replay_survives_repository_reconstruction_and_default_drift(
    tmp_path: Path,
) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    first_repo = TurnEnvelopeRepository(workspace)
    first = await first_repo.claim(
        _payload(),
        defaults=TurnDefaults(("xhs", "zhihu"), 2, False),
    )
    reconstructed = TurnEnvelopeRepository(workspace)
    replay = await reconstructed.claim(
        _payload(),
        defaults=TurnDefaults(("xhs",), 5, True),
    )
    conflict = await reconstructed.claim(
        _payload(query="不同请求"),
        defaults=TurnDefaults(("xhs",), 5, True),
    )
    assert first.created and not first.conflict
    assert replay.replayed and not replay.conflict
    assert replay.envelope.fingerprint == first.envelope.fingerprint
    assert replay.envelope.canonical_payload == first.envelope.canonical_payload
    assert conflict.conflict


def test_chat_request_rejects_missing_blank_unknown_and_invalid_platforms() -> None:
    app = FastAPI()
    app.include_router(chat.router, prefix="/api")
    client = TestClient(app)
    invalid = (
        {"source_turn_id": "turn", "query": "hi"},
        {"session_id": " ", "source_turn_id": "turn", "query": "hi"},
        {"session_id": "s", "source_turn_id": " ", "query": "hi"},
        {"session_id": "s", "source_turn_id": "t", "query": "hi", "ui_only": True},
        {
            "session_id": "s",
            "source_turn_id": "t",
            "query": "hi",
            "options": {"platforms": ["bilibili"]},
        },
        {
            "session_id": "s",
            "source_turn_id": "t",
            "query": "hi",
            "options": {"approval": {"approval_id": " ", "decision": "approved"}},
        },
        {
            "session_id": "s",
            "source_turn_id": "t",
            "query": "hi",
            "options": {"approval": {"approval_id": "a", "decision": ""}},
        },
        {
            "session_id": "s",
            "source_turn_id": "t",
            "query": "hi",
            "options": {
                "approval": {"approval_id": "a", "decision": "approved", "ui": True}
            },
        },
        {
            "session_id": "s",
            "source_turn_id": "t",
            "query": "hi",
            "options": {"platforms": ["xhs"], "unknown": True},
        },
        {
            "session_id": "s",
            "source_turn_id": "t",
            "query": "hi",
            "options": {"max_iterations": "2"},
        },
        {
            "session_id": "s",
            "source_turn_id": "t",
            "query": "hi",
            "options": {"deep_mode": "false"},
        },
    )
    for payload in invalid:
        response = client.post("/api/chat", json=payload)
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_envelope_conflict_stops_before_classification_and_research(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    envelope_repository = TurnEnvelopeRepository(workspace)
    monkeypatch.setattr(chat, "ResearchWorkspaceStore", lambda: workspace)
    monkeypatch.setattr(
        chat,
        "turn_envelope_repository_factory",
        lambda: envelope_repository,
    )

    first = chat.ChatRequest(**_payload(query="请告诉我怎么使用green flag"))
    _ = [chunk async for chunk in chat._stream_graph(first)]

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("conflict must stop before classification/retrieval")

    monkeypatch.setattr(chat.turn_dispatcher, "dispatch", forbidden)
    monkeypatch.setattr(chat, "retrieve_relevant_context", forbidden)
    conflict = chat.ChatRequest(**_payload(query="租房押金避坑"))
    chunks = [chunk async for chunk in chat._stream_graph(conflict)]
    events = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in chunks
        if chunk != "data: [DONE]\n\n"
    ]
    assert [event["type"] for event in events] == [
        "turn_ack",
        "turn_conflict",
        "chat_reply",
    ]


@pytest.mark.asyncio
async def test_exact_api_replay_after_repository_reconstruction_has_zero_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    monkeypatch.setattr(chat, "ResearchWorkspaceStore", lambda: workspace)
    monkeypatch.setattr(
        chat,
        "turn_envelope_repository_factory",
        lambda: TurnEnvelopeRepository(workspace),
    )
    request = chat.ChatRequest(**_payload(query="请告诉我怎么使用green flag"))
    _ = [chunk async for chunk in chat._stream_graph(request)]

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("exact replay must stop before classification/retrieval")

    monkeypatch.setattr(chat.turn_dispatcher, "dispatch", forbidden)
    monkeypatch.setattr(chat, "retrieve_relevant_context", forbidden)
    chunks = [chunk async for chunk in chat._stream_graph(request)]
    events = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in chunks
        if chunk != "data: [DONE]\n\n"
    ]
    first_events = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in _
        if chunk != "data: [DONE]\n\n"
    ]
    assert [event["type"] for event in events] == [
        event["type"] for event in first_events
    ]
    assert [event["event_id"] for event in events] == [
        event["event_id"] for event in first_events
    ]
    route = next(event for event in events if event["type"] == "route_decision")
    reply = next(event for event in events if event["type"] == "chat_reply")
    assert route["payload"]["action"] == "introduce_product"
    assert reply["payload"] == next(
        event["payload"] for event in first_events if event["type"] == "chat_reply"
    )


@pytest.mark.asyncio
async def test_product_help_persists_reserved_control_topic_excluded_from_memory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    workspace = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    repository = TurnEnvelopeRepository(workspace)
    monkeypatch.setattr(chat, "ResearchWorkspaceStore", lambda: workspace)
    monkeypatch.setattr(chat, "turn_envelope_repository_factory", lambda: repository)
    request = chat.ChatRequest(
        session_id="control-session",
        source_turn_id="control-turn",
        query="请告诉我怎么使用green flag",
    )
    _ = [chunk async for chunk in chat._stream_graph(request)]

    async with workspace.connect() as db:
        topics = await db.execute_fetchall(
            "SELECT id, current_intent FROM topics WHERE session_id=?",
            ("control-session",),
        )
        messages = await db.execute_fetchall(
            "SELECT role, content FROM messages WHERE session_id=? ORDER BY created_at",
            ("control-session",),
        )
        runs = await db.execute_fetchall(
            "SELECT id FROM runs WHERE session_id=?",
            ("control-session",),
        )
    assert len(topics) == 1 and topics[0][1] == CONTROL_TOPIC_INTENT
    assert [role for role, _content in messages] == ["user", "assistant"]
    assert runs == []
    resolution = await TopicMemoryService(workspace).resolve(
        session_id="control-session",
        topic_id=str(topics[0][0]),
    )
    assert resolution.status is TopicResolutionStatus.NOT_FOUND
