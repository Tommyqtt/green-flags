"""
FastMCP server entrypoint.

Exposes MediaCrawler capabilities as MCP tools with:
- Rate limiting (1 req / 3s per platform, enforced here)
- PII hashing (author IDs are SHA-256-ed before returning)
- Error isolation (returns empty list + log on failure, never throws to agent)

Transport:
  stdio (default)  — for Claude Desktop / Cursor / local agents
  sse              — for HTTP clients (docker-compose setup)
"""

from __future__ import annotations

import logging
import os
import sys

import structlog
from fastmcp import FastMCP

from media_crawler_mcp.tools.bilibili import register_bilibili_tools
from media_crawler_mcp.tools.tieba import register_tieba_tools
from media_crawler_mcp.tools.xhs import register_xhs_tools
from media_crawler_mcp.tools.zhihu import register_zhihu_tools


def _configure_stdio_logging() -> None:
    """MCP stdio transport requires stdout to be JSON-RPC only; log to stderr."""
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(),
        ],
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
    )
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)


logger = structlog.get_logger(__name__)

mcp = FastMCP(
    name="media-crawler-mcp",
    instructions=(
        "Tools for searching Chinese UGC platforms (Xiaohongshu, Zhihu, Tieba, Bilibili). "
        "Use get_comments to fetch high-value user experience data from post comment sections. "
        "Rate limit: 1 request per 3 seconds per platform."
    ),
)

# Register all platform tools
register_xhs_tools(mcp)
register_zhihu_tools(mcp)
register_tieba_tools(mcp)
register_bilibili_tools(mcp)


@mcp.tool()
async def health_check() -> dict:
    """Check which platforms are available and ready.

    Returns per-platform status:
      ok          — wired in adapter + cookie or saved session present
      unavailable — wired but no auth configured (needs login)
      stub        — tool registered but crawler not yet implemented
      error: ...  — unexpected exception
    """
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    adapter = get_adapter()
    statuses: dict[str, str] = {}

    for platform in ["xhs", "zhihu", "tieba", "bilibili"]:
        try:
            statuses[platform] = adapter.platform_status(platform)
        except Exception as exc:
            statuses[platform] = f"error: {exc}"

    overall = "ok" if any(s == "ok" for s in statuses.values()) else "degraded"
    return {"status": overall, "platforms": statuses}


def main() -> None:
    transport = os.getenv("MCP_TRANSPORT", "stdio")

    if transport == "sse":
        logger.info("mcp_server_starting", transport=transport)
        port = int(os.getenv("MCP_SSE_PORT", "8001"))
        mcp.run(transport="sse", host="0.0.0.0", port=port)
    else:
        _configure_stdio_logging()
        mcp.run(transport="stdio", show_banner=False, log_level="error")


if __name__ == "__main__":
    main()
