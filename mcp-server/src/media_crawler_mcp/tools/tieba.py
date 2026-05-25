"""Baidu Tieba MCP tools."""

from __future__ import annotations

import structlog
from fastmcp import FastMCP

from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

logger = structlog.get_logger(__name__)


def register_tieba_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    async def search_tieba(keyword: str, limit: int = 20) -> list[dict]:
        """Search Baidu Tieba posts.

        Args:
            keyword: Chinese search term
            limit: Maximum number of posts to return (1–50)

        Returns:
            List of Tieba post objects.
        """
        limit = min(max(1, limit), 50)
        adapter = get_adapter()
        posts = await adapter.search("tieba", keyword, limit=limit)
        logger.info("search_tieba_done", keyword=keyword, count=len(posts))
        return posts
