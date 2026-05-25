"""Zhihu MCP tools."""

from __future__ import annotations

from typing import Literal

import structlog
from fastmcp import FastMCP

from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

logger = structlog.get_logger(__name__)


def register_zhihu_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    async def search_zhihu(
        keyword: str,
        limit: int = 20,
        content_type: Literal["answer", "article"] = "answer",
    ) -> list[dict]:
        """Search Zhihu answers and articles.

        Args:
            keyword: Chinese search term (e.g. "日本签证 踩坑")
            limit: Maximum number of items to return (1–50)
            content_type: "answer" for Q&A answers, "article" for long-form articles

        Returns:
            List of Zhihu items with content, url, author_pseudonym, upvotes (voteup_count).
        """
        limit = min(max(1, limit), 50)
        adapter = get_adapter()
        items = await adapter.search("zhihu", keyword, limit=limit, content_type=content_type)
        logger.info("search_zhihu_done", keyword=keyword, count=len(items))
        return items
