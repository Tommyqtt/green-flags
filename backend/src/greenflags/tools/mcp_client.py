"""
MCP client wrapper.

Supports both stdio (local subprocess) and SSE (HTTP) transports.
The agent layer calls this instead of talking to MediaCrawler directly,
keeping the transport detail encapsulated here.
"""

from __future__ import annotations

import json
from typing import Any

import structlog

from greenflags.config import get_settings

logger = structlog.get_logger(__name__)
settings = get_settings()


class MCPClient:
    """Thin async wrapper around the MCP Python SDK client."""

    def __init__(self) -> None:
        self._session: Any = None  # mcp.ClientSession, populated on connect

    async def connect(self) -> None:
        """Establish connection to the MCP server."""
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
            command="python",
            args=["-m", "media_crawler_mcp.server"],
            cwd=settings.mcp_server_path,
        )
        # TODO: context-manage the lifecycle properly in Phase 2
        _read, _write = await stdio_client(params).__aenter__()
        self._session = await ClientSession(_read, _write).__aenter__()
        await self._session.initialize()
        logger.info("mcp_client_connected", transport="stdio")

    async def _connect_sse(self) -> None:
        """Connect to mcp-server over HTTP SSE transport."""
        from mcp import ClientSession
        from mcp.client.sse import sse_client

        url = f"{settings.mcp_server_url}/sse"
        _read, _write = await sse_client(url).__aenter__()
        self._session = await ClientSession(_read, _write).__aenter__()
        await self._session.initialize()
        logger.info("mcp_client_connected", transport="sse", url=url)

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        """Call an MCP tool and return its parsed result."""
        if self._session is None:
            await self.connect()

        logger.debug("mcp_tool_call", tool=tool_name, args=arguments)
        result = await self._session.call_tool(tool_name, arguments)

        # MCP returns content as a list of TextContent; parse the first JSON blob
        if result.content:
            raw = result.content[0].text
            return json.loads(raw)
        return []

    async def list_tools(self) -> list[str]:
        """Return all tool names available on the server."""
        if self._session is None:
            await self.connect()
        tools = await self._session.list_tools()
        return [t.name for t in tools.tools]


# Module-level singleton (lazily connected)
_client: MCPClient | None = None


def get_mcp_client() -> MCPClient:
    global _client
    if _client is None:
        _client = MCPClient()
    return _client
