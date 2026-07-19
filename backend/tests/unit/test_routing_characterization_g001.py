"""G001 RED characterization tests for the routing cleanup.

These tests intentionally describe the approved target behavior before the
production routing refactor.  Keep them isolated from pre-existing dirty test
files so the original worktree changes remain attributable to their owner.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from greenflags.config import get_settings
from greenflags.storage.research_workspace import ResearchWorkspaceStore
from greenflags.tools.mcp_client import MCPClient


def _decode_sse(chunks: list[str]) -> list[dict[str, Any]]:
    return [
        json.loads(chunk.removeprefix("data: "))
        for chunk in chunks
        if chunk != "data: [DONE]\n\n"
    ]


@pytest.mark.asyncio
async def test_product_help_prompt_is_chat_reply_with_zero_research_side_effects(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The screenshot prompt must introduce Green Flags and never enter research."""

    import greenflags.api.chat as chat

    side_effect_calls = {
        "report_cache_read": 0,
        "report_cache_write": 0,
        "auth_preflight": 0,
        "rag_retrieval": 0,
        "build_graph": 0,
        "crawler_tool": 0,
    }

    async def forbidden_async(name: str, *_args: Any, **_kwargs: Any) -> Any:
        side_effect_calls[name] += 1
        raise AssertionError(f"product-help route called forbidden side effect: {name}")

    def forbidden_sync(name: str) -> Callable[..., Any]:
        def fail(*_args: Any, **_kwargs: Any) -> Any:
            side_effect_calls[name] += 1
            raise AssertionError(f"product-help route called forbidden side effect: {name}")

        return fail

    async def noop() -> None:
        return None

    monkeypatch.setattr(
        chat,
        "ResearchWorkspaceStore",
        lambda: ResearchWorkspaceStore(tmp_path / "workspace.sqlite3"),
    )
    monkeypatch.setattr(
        chat,
        "get_cached_report",
        lambda *args, **kwargs: forbidden_async("report_cache_read", *args, **kwargs),
    )
    monkeypatch.setattr(
        chat,
        "set_cached_report",
        lambda *args, **kwargs: forbidden_async("report_cache_write", *args, **kwargs),
    )
    monkeypatch.setattr(
        chat,
        "check_platform_auth",
        lambda *args, **kwargs: forbidden_async("auth_preflight", *args, **kwargs),
    )
    monkeypatch.setattr(
        chat,
        "retrieve_relevant_context",
        lambda *args, **kwargs: forbidden_async("rag_retrieval", *args, **kwargs),
    )
    monkeypatch.setattr(chat, "build_graph", forbidden_sync("build_graph"))

    async def forbidden_crawler_tool(
        _client: MCPClient,
        _tool_name: str,
        _arguments: dict[str, Any],
    ) -> Any:
        side_effect_calls["crawler_tool"] += 1
        raise AssertionError("product-help route called a crawler/MCP tool")

    monkeypatch.setattr(MCPClient, "call_tool", forbidden_crawler_tool)
    monkeypatch.setattr(chat, "close_redis", noop)

    request = chat.ChatRequest(
        session_id="g001-product-help",
        source_turn_id="g001-product-help-turn",
        query="请告诉我怎么使用green flag",
    )
    chunks = [chunk async for chunk in chat._stream_graph(request)]
    events = _decode_sse(chunks)

    failures: list[str] = []
    called = {name: count for name, count in side_effect_calls.items() if count}
    if called:
        failures.append(f"research side effects must all remain zero; observed {called}")

    event_types = [event["type"] for event in events]
    expected_types = ["turn_ack", "turn_classified", "route_decision", "chat_reply"]
    if event_types != expected_types:
        failures.append(f"expected normal product-help SSE {expected_types}, got {event_types}")

    classified = next((event for event in events if event["type"] == "turn_classified"), None)
    if classified is None or classified["payload"].get("intent") != "product_help":
        observed = classified["payload"].get("intent") if classified else None
        failures.append(f"expected semantic intent 'product_help', got {observed!r}")

    decision = next((event for event in events if event["type"] == "route_decision"), None)
    if decision is None or decision["payload"].get("action") != "introduce_product":
        observed = decision["payload"].get("action") if decision else None
        failures.append(f"expected action 'introduce_product', got {observed!r}")

    reply = next((event for event in events if event["type"] == "chat_reply"), None)
    if reply is None or "避雷" not in reply["payload"].get("message", ""):
        failures.append("expected a normal chat_reply that introduces the pitfall-research product")

    if chunks[-1] != "data: [DONE]\n\n":
        failures.append("expected the literal SSE [DONE] sentinel")

    assert not failures, "\n".join(failures)


def test_default_workspace_db_path_is_absolute_and_cwd_independent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repo-root and backend launches must select one canonical workspace DB."""

    repo_root = Path(__file__).resolve().parents[3]
    expected = (
        repo_root / "backend" / "data" / "greenflags-workspace.sqlite3"
    ).resolve()
    monkeypatch.setenv("WORKSPACE_DB_PATH", str(expected))

    get_settings.cache_clear()
    monkeypatch.chdir(repo_root)
    root_launch_path = ResearchWorkspaceStore().db_path
    root_launch_resolved = root_launch_path.resolve()

    get_settings.cache_clear()
    monkeypatch.chdir(repo_root / "backend")
    backend_launch_path = ResearchWorkspaceStore().db_path
    backend_launch_resolved = backend_launch_path.resolve()
    get_settings.cache_clear()

    failures: list[str] = []
    if not root_launch_path.is_absolute():
        failures.append(f"repo-root launch returned relative path: {root_launch_path}")
    if not backend_launch_path.is_absolute():
        failures.append(f"backend launch returned relative path: {backend_launch_path}")
    if root_launch_resolved != backend_launch_resolved:
        failures.append(
            "workspace path drifted with cwd: "
            f"repo-root={root_launch_resolved}, backend={backend_launch_resolved}"
        )
    if root_launch_resolved != expected or backend_launch_resolved != expected:
        failures.append(
            f"both launches must select canonical {expected}; "
            f"got {root_launch_resolved} and {backend_launch_resolved}"
        )

    assert not failures, "\n".join(failures)
