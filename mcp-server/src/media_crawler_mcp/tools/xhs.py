"""Xiaohongshu (Little Red Book) MCP tools."""

from __future__ import annotations

from typing import Literal

import structlog
from fastmcp import FastMCP

from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter
from media_crawler_mcp.tools._adapter_call import invoke_adapter

logger = structlog.get_logger(__name__)


def register_xhs_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    async def search_xhs(
        keyword: str,
        limit: int = 20,
        sort: Literal["general", "latest", "hot"] = "general",
    ) -> list[dict] | dict:
        """Search Xiaohongshu (Little Red Book) posts.

        Args:
            keyword: Chinese search term (e.g. "日本签证 避雷")
            limit: Maximum number of posts to return (1–50)
            sort: Ranking mode — general (default), latest, or hot

        Returns:
            List of post objects with title, content, url, author_pseudonym, upvotes, comment_count.
        """
        limit = min(max(1, limit), 50)
        adapter = get_adapter()

        async def _run() -> list[dict]:
            posts = await adapter.search("xhs", keyword, limit=limit, sort=sort)
            logger.info("search_xhs_done", keyword=keyword, count=len(posts))
            return posts

        return await invoke_adapter(_run)

    @mcp.tool()
    async def search_xhs_batch(
        keywords: list[str],
        limit: int = 20,
        sort: Literal["general", "latest", "hot"] = "general",
    ) -> list[dict] | dict:
        """Search Xiaohongshu for multiple keywords in one browser session.

        Args:
            keywords: Chinese search terms (deduped; capped by MEDIACRAWLER_MAX_KEYWORDS_PER_RUN)
            limit: Maximum posts per keyword (1–50)
            sort: Ranking mode — general (default), latest, or hot

        Returns:
            Combined list of post objects from all keywords.
        """
        limit = min(max(1, limit), 50)
        adapter = get_adapter()

        async def _run() -> list[dict]:
            posts = await adapter.search_batch(
                "xhs",
                keywords,
                limit_per_keyword=limit,
                sort=sort,
            )
            logger.info("search_xhs_batch_done", keywords=keywords, count=len(posts))
            return posts

        return await invoke_adapter(_run)


    @mcp.tool()
    async def get_xhs_post_detail(post_id: str) -> dict | None:
        """Fetch full content of a Xiaohongshu post by ID.

        Args:
            post_id: The post ID from a search_xhs result.

        Returns:
            Full post dict including images and complete text, or null if not found.
        """
        adapter = get_adapter()

        async def _run() -> dict | None:
            return await adapter.get_post_detail("xhs", post_id)

        return await invoke_adapter(_run)
