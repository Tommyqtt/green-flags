"""Authentication lifecycle tests."""

from __future__ import annotations

import json

import pytest


class FakeMCPClient:
    def __init__(self, responses: dict[str, dict] | None = None):
        self.responses = responses or {}
        self.calls: list[tuple[str, dict]] = []

    async def connect(self) -> None:
        return None

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        platform = arguments["platform"]
        return self.responses.get(platform, {"platform": platform, "status": "authenticated"})


@pytest.mark.asyncio
async def test_check_platform_auth_is_sequential_and_deduped(monkeypatch):
    import greenflags.auth as auth

    client = FakeMCPClient()
    monkeypatch.setattr(auth, "get_mcp_client", lambda: client)

    results = await auth.check_platform_auth(["xhs", "zhihu", "xhs"])

    assert [result["platform"] for result in results] == ["xhs", "zhihu"]
    assert client.calls == [
        ("check_auth", {"platform": "xhs", "active": True}),
        ("check_auth", {"platform": "zhihu", "active": True}),
    ]


@pytest.mark.asyncio
async def test_cli_auth_recovery_logs_in_then_resumes(monkeypatch):
    import greenflags.__main__ as cli_module
    import greenflags.auth as auth

    async def fake_check(_platforms, *, active):
        assert active is True
        return [{"platform": "xhs", "status": "expired", "message": "expired"}]

    async def fake_login(platform):
        assert platform == "xhs"
        return {"platform": platform, "status": "authenticated", "message": "ok"}

    monkeypatch.setattr(auth, "check_platform_auth", fake_check)
    monkeypatch.setattr(auth, "login_platform_qrcode", fake_login)
    monkeypatch.setattr(cli_module.click, "confirm", lambda *_args, **_kwargs: True)

    await cli_module._ensure_cli_platform_auth(["xhs"])


@pytest.mark.asyncio
async def test_chat_stream_stops_with_auth_required(monkeypatch, tmp_path):
    import greenflags.api.chat as chat
    from greenflags.routing.research_entry import (
        ChatPolicyGrantFactory,
        ExplicitInvocationGrantFactory,
        ResearchEntryFacade,
        ResearchEntryRepository,
    )
    from greenflags.storage.research_workspace import ResearchWorkspaceStore

    workspace = ResearchWorkspaceStore(tmp_path / "auth-workspace.sqlite3")
    repository = ResearchEntryRepository(workspace)

    async def no_cache(*_args, **_kwargs):
        return None

    async def fake_auth(*_args, **_kwargs):
        return [{"platform": "xhs", "status": "expired", "message": "scan again"}]

    async def noop():
        return None

    monkeypatch.setattr(chat, "get_cached_report", no_cache)
    monkeypatch.setattr(chat, "check_platform_auth", fake_auth)
    monkeypatch.setattr(chat, "close_redis", noop)
    monkeypatch.setattr(chat, "ResearchWorkspaceStore", lambda: workspace)
    monkeypatch.setattr(
        chat,
        "research_entry_components_factory",
        lambda: (
            repository,
            ChatPolicyGrantFactory(repository),
            ExplicitInvocationGrantFactory(repository),
            ResearchEntryFacade(repository),
        ),
    )

    request = chat.ChatRequest(
        session_id="auth-test-session",
        source_turn_id="auth-test-turn",
        query="我想避雷办理日本签证",
        options=chat.ChatOptions(platforms=["xhs"]),
    )
    chunks = [chunk async for chunk in chat._stream_graph(request)]

    events = [json.loads(chunk.removeprefix("data: ")) for chunk in chunks if chunk != "data: [DONE]\n\n"]
    event_types = [event["type"] for event in events]
    assert event_types == [
        "turn_ack",
        "turn_classified",
        "route_decision",
        "goal_contract",
        "branch_start",
        "memory_used",
        "rag_retrieval",
        "branch_result",
        "recovery",
        "auth_required",
    ]
    assert chunks[-1] == "data: [DONE]\n\n"
    auth_event = events[-1]
    assert auth_event["payload"]["platforms"] == [
        {"platform": "xhs", "status": "expired", "message": "scan again"}
    ]

    assert auth_event["payload"]["login_endpoint_template"] == "/api/auth/login/{platform}"
    assert auth_event["payload"]["retryable"] is True
    assert auth_event["payload"]["workspace"]["session_id"]
    assert auth_event["payload"]["workspace"]["topic_id"]
    assert auth_event["payload"]["workspace"]["run_id"]
