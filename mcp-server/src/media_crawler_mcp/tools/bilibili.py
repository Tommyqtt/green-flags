"""Bilibili MCP tools (video metadata only — no video download)."""

from __future__ import annotations

import structlog
from fastmcp import FastMCP

from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter
from media_crawler_mcp.tools._adapter_call import invoke_adapter

logger = structlog.get_logger(__name__)


def register_bilibili_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    async def search_bilibili(keyword: str, limit: int = 10) -> list[dict] | dict:
        """Search Bilibili videos (returns metadata and comments, not video content).

        Args:
            keyword: Chinese search term
            limit: Maximum number of videos to return (1–20)

        Returns:
            List of video objects with title, desc, url, author_pseudonym, play_count.
        """
        limit = min(max(1, limit), 20)
        adapter = get_adapter()

        async def _run() -> list[dict]:
            videos = await adapter.search("bilibili", keyword, limit=limit)
            logger.info("search_bilibili_done", keyword=keyword, count=len(videos))
            return videos

        return await invoke_adapter(_run)

    @mcp.tool()
    async def get_post_detail(platform: str, post_id: str) -> dict | None:
        """Fetch full content of a post on any supported platform.

        Args:
            platform: One of "xhs", "zhihu", "tieba", "bilibili"
            post_id: The post ID from a search result

        Returns:
            Full post dict or null if not found.
        """
        adapter = get_adapter()

        async def _run() -> dict | None:
            return await adapter.get_post_detail(platform, post_id)

        return await invoke_adapter(_run)

    @mcp.tool()
    async def get_comments(platform: str, post_id: str, limit: int = 50) -> list[dict] | dict:
        """Fetch comments for a post. This is the highest-value data source.

        Comments often contain the most candid user experiences, including
        specific pitfalls not mentioned in the post body.

        Args:
            platform: One of "xhs", "zhihu", "tieba", "bilibili"
            post_id: The post ID from a search result
            limit: Maximum number of comments to return (1–100)

        Returns:
            List of comment objects with content, author_pseudonym, upvotes.
        """
        limit = min(max(1, limit), 100)
        adapter = get_adapter()

        async def _run() -> list[dict]:
            comments = await adapter.get_comments(platform, post_id, limit=limit)
            logger.info(
                "get_comments_done", platform=platform, post_id=post_id, count=len(comments)
            )
            return comments

        return await invoke_adapter(_run)
