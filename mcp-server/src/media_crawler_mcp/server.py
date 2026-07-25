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

from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter
from media_crawler_mcp.tools._adapter_call import invoke_adapter
from media_crawler_mcp.tools.auth import register_auth_tools
from media_crawler_mcp.tools.bilibili import register_bilibili_tools
from media_crawler_mcp.tools.tieba import register_tieba_tools
from media_crawler_mcp.tools.weibo import register_weibo_tools
from media_crawler_mcp.tools.xhs import register_xhs_tools
from media_crawler_mcp.tools.zhihu import register_zhihu_tools


def _configure_stdio_logging() -> None:
    """MCP stdio transport requires stdout to be JSON-RPC only; log to stderr."""
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="%Y-%m-%d %H:%M:%S", utc=False),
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
register_auth_tools(mcp)
register_xhs_tools(mcp)
register_zhihu_tools(mcp)
register_tieba_tools(mcp)
register_weibo_tools(mcp)
register_bilibili_tools(mcp)


@mcp.tool()
async def prefetch_comments(
    platform: str,
    post_ids: list[str],
    limit: int = 50,
) -> dict:
    """Warm the comment cache for multiple posts in a single browser session.

    Call this once with all post IDs before calling get_comments individually.
    This collapses N browser launches into 1, dramatically reducing crawl time
    for Zhihu, Tieba, and Weibo.

    Args:
        platform: "xhs", "zhihu", "tieba", or "weibo"
        post_ids: List of post IDs to prefetch comments for
        limit: Max comments per post

    Returns:
        {"platform": ..., "prefetched": <number of comment rows now cached>}
    """
    adapter = get_adapter()

    async def _run() -> dict:
        count = await adapter.prefetch_comments(platform, post_ids, limit=limit)
        logger.info(
            "prefetch_comments_done",
            platform=platform,
            posts=len(post_ids),
            prefetched=count,
        )
        return {"platform": platform, "prefetched": count}

    return await invoke_adapter(_run)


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
    auth: dict[str, dict] = {}

    for platform in ["xhs", "zhihu", "tieba", "weibo", "bilibili"]:
        try:
            detail = await adapter.check_auth(platform, active=False)
            auth[platform] = detail
            statuses[platform] = adapter.platform_status(platform)
        except Exception as exc:
            statuses[platform] = f"error: {exc}"
            auth[platform] = {
                "platform": platform,
                "status": "probe_failed",
                "active": False,
                "credential_source": "none",
                "message": str(exc),
            }

    overall = "ok" if any(s == "ok" for s in statuses.values()) else "degraded"
    return {"status": overall, "platforms": statuses, "auth": auth}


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
