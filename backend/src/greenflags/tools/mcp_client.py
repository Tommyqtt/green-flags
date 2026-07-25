"""
MCP client wrapper.

Supports both stdio (local subprocess) and SSE (HTTP) transports.
The agent layer calls this instead of talking to MediaCrawler directly,
keeping the transport detail encapsulated here.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import AbstractAsyncContextManager
from typing import Any

import structlog

from greenflags.config import get_settings

logger = structlog.get_logger(__name__)
settings = get_settings()


class MCPClient:
    """Thin async wrapper around the MCP Python SDK client."""

    def __init__(self) -> None:
        self._session: Any = None  # mcp.ClientSession, populated on connect
        self._transport_cm: AbstractAsyncContextManager[Any] | None = None
        self._session_cm: AbstractAsyncContextManager[Any] | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        """Establish connection to the MCP server."""
        async with self._lock:
            if self._session is not None:
                return

            transport = settings.mcp_transport

            if transport == "stdio":
                await self._connect_stdio()
            elif transport == "sse":
                await self._connect_sse()
            else:
                raise ValueError(f"Unknown MCP transport: {transport}")

    async def _connect_stdio(self) -> None:
        """Launch mcp-server as a subprocess and connect via stdio."""
        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "media_crawler_mcp.server"],
            cwd=settings.mcp_server_path,
            env={
                **os.environ,
                "MCP_TRANSPORT": "stdio",
                "FASTMCP_SHOW_SERVER_BANNER": "false",
                "FASTMCP_LOG_ENABLED": "false",
                "TERM": os.environ.get("TERM") or "xterm-256color",
                "MEDIACRAWLER_MAX_KEYWORDS_PER_RUN": str(settings.mediacrawler_max_keywords_per_run),
                "MEDIACRAWLER_MAX_POSTS_PER_KEYWORD": str(settings.mediacrawler_max_posts_per_keyword),
                "MEDIACRAWLER_BROWSER_LAUNCH_TIMEOUT": str(settings.mediacrawler_browser_launch_timeout),
                "MEDIACRAWLER_COMMENTS_DURING_SEARCH": (
                    "true" if settings.mediacrawler_comments_during_search else "false"
                ),
                "MEDIACRAWLER_MAX_COMMENTS_PER_NOTE": str(settings.mediacrawler_max_comments_per_note),
                "MEDIACRAWLER_HEADLESS": "true" if settings.mediacrawler_headless else "false",
                "MEDIACRAWLER_XHS_COOKIE": settings.mediacrawler_xhs_cookie,
                "MEDIACRAWLER_ZHIHU_COOKIE": settings.mediacrawler_zhihu_cookie,
                "MEDIACRAWLER_TIEBA_COOKIE": settings.mediacrawler_tieba_cookie,
                "MEDIACRAWLER_WEIBO_COOKIE": settings.mediacrawler_weibo_cookie,
                "AUTH_BROWSER_LOCK_TIMEOUT_SECONDS": str(
                    settings.auth_browser_lock_timeout_seconds
                ),
            },
        )
        self._transport_cm = stdio_client(params)
        read_stream, write_stream = await self._transport_cm.__aenter__()
        self._session_cm = ClientSession(read_stream, write_stream)
        self._session = await self._session_cm.__aenter__()
        await self._session.initialize()
        logger.info("mcp_client_connected", transport="stdio")

    async def _connect_sse(self) -> None:
        """Connect to mcp-server over HTTP SSE transport."""
        from mcp import ClientSession
        from mcp.client.sse import sse_client

        url = f"{settings.mcp_server_url}/sse"
        self._transport_cm = sse_client(url)
        read_stream, write_stream = await self._transport_cm.__aenter__()
        self._session_cm = ClientSession(read_stream, write_stream)
        self._session = await self._session_cm.__aenter__()
        await self._session.initialize()
        logger.info("mcp_client_connected", transport="sse", url=url)

    async def disconnect(self) -> None:
        """Close the MCP session and subprocess (session first, then transport)."""
        async with self._lock:
            session_cm = self._session_cm
            transport_cm = self._transport_cm
            self._session_cm = None
            self._session = None
            self._transport_cm = None

        if session_cm is not None:
            await self._exit_context(session_cm, "session")
        if transport_cm is not None:
            await self._exit_context(transport_cm, "transport")
        logger.info("mcp_client_disconnected")

    @staticmethod
    async def _exit_context(cm: AbstractAsyncContextManager[Any], label: str) -> None:
        try:
            await cm.__aexit__(None, None, None)
        except RuntimeError as exc:
            # anyio cancel-scope teardown if the loop exits before explicit disconnect
            if "cancel scope" in str(exc).lower():
                logger.debug("mcp_disconnect_suppressed", part=label, error=str(exc))
            else:
                raise

    async def _ensure_connected(self) -> Any:
        if self._session is not None:
            return self._session
        await self.connect()
        if self._session is None:
            raise RuntimeError("MCP client failed to connect")
        return self._session

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        """Call an MCP tool and return its parsed result."""
        session = await self._ensure_connected()
        logger.debug("mcp_tool_call", tool=tool_name, args=arguments)
        result = await session.call_tool(tool_name, arguments)

        # MCP returns content as a list of TextContent; parse the first JSON blob
        if result.content:
            raw = result.content[0].text
            return json.loads(raw)
        return []

    async def list_tools(self) -> list[str]:
        """Return all tool names available on the server."""
        session = await self._ensure_connected()
        tools = await session.list_tools()
        return [t.name for t in tools.tools]

    async def __aenter__(self) -> MCPClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.disconnect()


# Module-level singleton (lazily connected)
_client: MCPClient | None = None
_client_use_lock = asyncio.Lock()


def get_mcp_client() -> MCPClient:
    global _client
    if _client is None:
        _client = MCPClient()
    return _client


def mcp_client_use_lock() -> asyncio.Lock:
    """Serialize access to the process-wide MCP stdio client."""
    return _client_use_lock


async def close_mcp_client() -> None:
    """Disconnect and reset the module singleton (call before event loop shutdown)."""
    global _client
    if _client is None:
        return
    await _client.disconnect()
    _client = None
