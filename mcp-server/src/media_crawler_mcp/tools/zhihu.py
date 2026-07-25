"""Zhihu MCP tools."""

from __future__ import annotations

from typing import Literal

import structlog
from fastmcp import FastMCP

from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter
from media_crawler_mcp.tools._adapter_call import invoke_adapter

logger = structlog.get_logger(__name__)


def register_zhihu_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    async def search_zhihu(
        keyword: str,
        limit: int = 20,
        content_type: Literal["answer", "article"] = "answer",
    ) -> list[dict] | dict:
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

        async def _run() -> list[dict]:
            items = await adapter.search("zhihu", keyword, limit=limit, content_type=content_type)
            logger.info("search_zhihu_done", keyword=keyword, count=len(items))
            return items

        return await invoke_adapter(_run)

    @mcp.tool()
    async def search_zhihu_batch(
        keywords: list[str],
        limit_per_keyword: int = 20,
    ) -> list[dict] | dict:
        """Search Zhihu for multiple keywords in a single browser session.

        Prefer this over repeated search_zhihu calls — it opens one browser
        session for all keywords instead of one per keyword.

        Args:
            keywords: List of Chinese search terms (max 10)
            limit_per_keyword: Max results per keyword (1–50)

        Returns:
            Combined list of Zhihu items from all keywords.
        """
        keywords = [k for k in keywords if k and k.strip()][:10]
        if not keywords:
            return []
        limit_per_keyword = min(max(1, limit_per_keyword), 50)
        adapter = get_adapter()

        async def _run() -> list[dict]:
            items = await adapter.search_batch(
                "zhihu", keywords, limit_per_keyword=limit_per_keyword
            )
            logger.info("search_zhihu_batch_done", keywords=keywords, count=len(items))
            return items

        return await invoke_adapter(_run)
