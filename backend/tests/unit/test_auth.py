"""Authentication lifecycle tests."""

from __future__ import annotations

import asyncio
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
async def test_qr_login_holds_client_use_lock_through_disconnect(monkeypatch):
    import greenflags.auth as auth

    client = FakeMCPClient()
    close_started = asyncio.Event()
    release_close = asyncio.Event()

    async def slow_close() -> None:
        close_started.set()
        await release_close.wait()

    monkeypatch.setattr(auth, "get_mcp_client", lambda: client)
    monkeypatch.setattr(auth, "close_mcp_client", slow_close)

    login_task = asyncio.create_task(auth.login_platform_qrcode("xhs"))
    await close_started.wait()
    probe_task = asyncio.create_task(auth.check_platform_auth(["zhihu"]))
    await asyncio.sleep(0)

    assert client.calls == [("login_qrcode", {"platform": "xhs"})]
    assert not probe_task.done()

    release_close.set()
    await login_task
    await probe_task
    assert client.calls == [
        ("login_qrcode", {"platform": "xhs"}),
        ("check_auth", {"platform": "zhihu", "active": True}),
    ]


@pytest.mark.asyncio
async def test_cli_auth_recovery_logs_in_then_resumes(monkeypatch, tmp_path):
    import greenflags.__main__ as cli_module
    import greenflags.auth as auth
    from greenflags.storage.research_workspace import ResearchWorkspaceStore

    async def fake_readiness(platforms, *, workspace, effective_cookies, force_active_preflight):
        assert force_active_preflight is True
        assert platforms == ["xhs"]
        return [{"platform": "xhs", "status": "expired", "decision": "require_login", "message": "expired"}]

    async def fake_login(platform, *, workspace=None):
        assert platform == "xhs"
        assert workspace is not None
        return {"platform": platform, "status": "authenticated", "message": "ok"}

    monkeypatch.setattr(auth, "check_platform_readiness", fake_readiness)
    monkeypatch.setattr(auth, "login_platform_qrcode", fake_login)
    monkeypatch.setattr(auth, "read_effective_platform_cookie", lambda _platform: "")
    monkeypatch.setattr(
        "greenflags.storage.research_workspace.ResearchWorkspaceStore",
        lambda *args, **kwargs: ResearchWorkspaceStore(tmp_path / "cli-auth.sqlite3"),
    )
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

    async def fake_readiness(*_args, **_kwargs):
        return [{"platform": "xhs", "status": "expired", "message": "scan again"}]

    async def noop():
        return None

    monkeypatch.setattr(chat, "get_cached_report", no_cache)
    monkeypatch.setattr(chat, "check_platform_readiness", fake_readiness)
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


@pytest.mark.asyncio
async def test_chat_preflight_busy_does_not_open_auth_recovery(monkeypatch, tmp_path):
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

    async def busy_readiness(*_args, **_kwargs):
        return [
            {
                "platform": "xhs",
                "status": "busy",
                "decision": "block_ambiguous",
                "message": "browser busy",
            }
        ]

    async def noop():
        return None

    monkeypatch.setattr(chat, "get_cached_report", no_cache)
    monkeypatch.setattr(chat, "check_platform_readiness", busy_readiness)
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
        session_id="busy-test-session",
        source_turn_id="busy-test-turn",
        query="我想避雷办理日本签证",
        options=chat.ChatOptions(platforms=["xhs"]),
    )
    chunks = [chunk async for chunk in chat._stream_graph(request)]
    events = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in chunks
        if chunk != "data: [DONE]\n\n"
    ]

    assert events[-1]["type"] == "recovery"
    assert events[-1]["payload"]["kind"] == "auth_busy"
    assert not any(event["type"] == "auth_required" for event in events)


@pytest.mark.asyncio
async def test_mid_crawl_auth_rejection_has_one_auth_terminal_and_no_report(
    monkeypatch, tmp_path
):
    import greenflags.api.chat as chat
    from greenflags.auth_errors import AuthRejectedError
    from greenflags.routing.research_entry import (
        ChatPolicyGrantFactory,
        ExplicitInvocationGrantFactory,
        ResearchEntryFacade,
        ResearchEntryRepository,
    )
    from greenflags.storage.research_workspace import ResearchWorkspaceStore

    workspace = ResearchWorkspaceStore(tmp_path / "auth-workspace.sqlite3")
    repository = ResearchEntryRepository(workspace)
    cache_writes: list[dict] = []

    async def no_cache(*_args, **_kwargs):
        return None

    async def record_cache_write(**kwargs):
        cache_writes.append(kwargs)

    async def ready(*_args, **_kwargs):
        return [{"platform": "xhs", "status": "authenticated", "decision": "allow"}]

    async def noop():
        return None

    class RejectingGraph:
        async def astream_events(self, *_args, **_kwargs):
            if False:
                yield {}
            raise AuthRejectedError(platform="xhs", message="session expired")

    monkeypatch.setattr(chat, "get_cached_report", no_cache)
    monkeypatch.setattr(chat, "set_cached_report", record_cache_write)
    monkeypatch.setattr(chat, "check_platform_readiness", ready)
    monkeypatch.setattr(chat, "build_graph", lambda _command: RejectingGraph())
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
        session_id="mid-crawl-auth-session",
        source_turn_id="mid-crawl-auth-turn",
        query="我想避雷办理日本签证",
        options=chat.ChatOptions(platforms=["xhs"]),
    )
    chunks = [chunk async for chunk in chat._stream_graph(request)]
    events = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in chunks
        if chunk != "data: [DONE]\n\n"
    ]
    terminal_types = [
        event["type"]
        for event in events
        if event["type"] in {"final_report", "auth_required", "error"}
    ]

    assert terminal_types == ["auth_required"]
    assert cache_writes == []
    async with workspace.connect() as db:
        rows = await db.execute_fetchall("SELECT status, report_json FROM runs")
    assert rows == [("auth_required", None)]
