"""API-level regression tests for the crawl intent gate."""

from __future__ import annotations

import json

import pytest

from greenflags.storage.research_workspace import ResearchWorkspaceStore


@pytest.mark.asyncio
async def test_capability_question_never_builds_research_graph(monkeypatch, tmp_path):
    import greenflags.api.chat as chat

    def fail_build_graph():
        raise AssertionError("capability questions must not build the crawl graph")

    async def noop():
        return None

    monkeypatch.setattr(
        chat,
        "ResearchWorkspaceStore",
        lambda: ResearchWorkspaceStore(tmp_path / "workspace.sqlite3"),
    )
    monkeypatch.setattr(chat, "build_graph", fail_build_graph)
    monkeypatch.setattr(chat, "close_redis", noop)

    request = chat.ChatRequest(
        session_id="routing-test",
        source_turn_id="routing-test-turn",
        query="你是做什么的",
    )
    chunks = [chunk async for chunk in chat._stream_graph(request)]

    events = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in chunks
        if chunk != "data: [DONE]\n\n"
    ]
    assert [event["type"] for event in events] == [
        "turn_ack",
        "turn_classified",
        "route_decision",
        "chat_reply",
    ]
    assert events[1]["payload"]["intent"] == "product_help"
    assert events[2]["payload"]["action"] == "introduce_product"
    assert "避雷" in events[3]["payload"]["message"]
    assert chunks[-1] == "data: [DONE]\n\n"
