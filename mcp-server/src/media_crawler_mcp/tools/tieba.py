"""Baidu Tieba MCP tools."""

from __future__ import annotations

import structlog
from fastmcp import FastMCP

from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter
from media_crawler_mcp.tools._adapter_call import invoke_adapter

logger = structlog.get_logger(__name__)


def register_tieba_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    async def search_tieba(keyword: str, limit: int = 20) -> list[dict] | dict:
        """Search Baidu Tieba posts.

        Args:
            keyword: Chinese search term
            limit: Maximum number of posts to return (1–50)

        Returns:
            List of Tieba post objects.
        """
        limit = min(max(1, limit), 50)
        adapter = get_adapter()

        async def _run() -> list[dict]:
            posts = await adapter.search("tieba", keyword, limit=limit)
            logger.info("search_tieba_done", keyword=keyword, count=len(posts))
            return posts

        return await invoke_adapter(_run)

    @mcp.tool()
    async def search_tieba_batch(
        keywords: list[str],
        limit_per_keyword: int = 20,
    ) -> list[dict] | dict:
        """Search Baidu Tieba for multiple keywords in a single browser session.

        Prefer this over repeated search_tieba calls — it opens one browser
        session for all keywords instead of one per keyword.

        Args:
            keywords: List of Chinese search terms (max 10)
            limit_per_keyword: Max results per keyword (1–50)

        Returns:
            Combined list of Tieba posts from all keywords.
        """
        keywords = [k for k in keywords if k and k.strip()][:10]
        if not keywords:
            return []
        limit_per_keyword = min(max(1, limit_per_keyword), 50)
        adapter = get_adapter()

        async def _run() -> list[dict]:
            posts = await adapter.search_batch(
                "tieba", keywords, limit_per_keyword=limit_per_keyword
            )
            logger.info("search_tieba_batch_done", keywords=keywords, count=len(posts))
            return posts

        return await invoke_adapter(_run)
