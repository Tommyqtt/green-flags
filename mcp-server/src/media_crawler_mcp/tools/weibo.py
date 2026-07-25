"""Weibo MCP tools."""

from __future__ import annotations

from typing import Literal

import structlog
from fastmcp import FastMCP

from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter
from media_crawler_mcp.tools._adapter_call import invoke_adapter

logger = structlog.get_logger(__name__)


def register_weibo_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    async def search_weibo(
        keyword: str,
        limit: int = 20,
        search_type: Literal["default", "real_time", "popular", "video"] = "default",
    ) -> list[dict] | dict:
        """Search Weibo posts.

        Args:
            keyword: Chinese search term
            limit: Maximum number of posts to return. Weibo pages in batches of 10.
            search_type: Weibo search mode: default, real_time, popular, or video.

        Returns:
            List of Weibo post objects.
        """
        limit = min(max(1, limit), 50)
        adapter = get_adapter()

        async def _run() -> list[dict]:
            posts = await adapter.search(
                "weibo", keyword, limit=limit, search_type=search_type
            )
            logger.info("search_weibo_done", keyword=keyword, count=len(posts))
            return posts

        return await invoke_adapter(_run)

    @mcp.tool()
    async def search_weibo_batch(
        keywords: list[str],
        limit_per_keyword: int = 20,
        search_type: Literal["default", "real_time", "popular", "video"] = "default",
    ) -> list[dict] | dict:
        """Search Weibo for multiple keywords in a single browser session.

        Args:
            keywords: List of Chinese search terms (max 10)
            limit_per_keyword: Max results per keyword. Weibo pages in batches of 10.
            search_type: Weibo search mode: default, real_time, popular, or video.

        Returns:
            Combined list of Weibo posts from all keywords.
        """
        keywords = [k for k in keywords if k and k.strip()][:10]
        if not keywords:
            return []
        limit_per_keyword = min(max(1, limit_per_keyword), 50)
        adapter = get_adapter()

        async def _run() -> list[dict]:
            posts = await adapter.search_batch(
                "weibo",
                keywords,
                limit_per_keyword=limit_per_keyword,
                search_type=search_type,
            )
            logger.info("search_weibo_batch_done", keywords=keywords, count=len(posts))
            return posts

        return await invoke_adapter(_run)
