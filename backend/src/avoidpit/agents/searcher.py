"""
Searcher Agent Node.

Responsibility: Execute the SearchPlan via MCP tools in parallel.
For each top-N post, also fetches comments (highest-leverage data source).

Concurrency: max 4 parallel MCP calls, 1 req/3s per platform.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import structlog

from avoidpit.agents.state import GraphState
from avoidpit.config import get_settings
from avoidpit.schemas import (
    FetchMetadata,
    Platform,
    RawCorpus,
    TraceEvent,
    TraceEventType,
)
from avoidpit.tools.mcp_client import get_mcp_client

logger = structlog.get_logger(__name__)
settings = get_settings()

# Semaphore limits total in-flight MCP calls
_SEMAPHORE = asyncio.Semaphore(settings.max_concurrent_mcp_calls)


async def _search_platform_angle(
    mcp_client,
    platform: Platform,
    keywords: list[str],
    limit: int,
) -> tuple[list, list]:
    """Run one (platform × keyword_group) search and fetch comments for top posts."""
    posts = []
    comments = []

    for keyword in keywords:
        async with _SEMAPHORE:
            try:
                tool_name = f"search_{platform.value}"
                raw_posts = await mcp_client.call_tool(tool_name, {"keyword": keyword, "limit": limit})
                posts.extend(raw_posts)

                # Fetch comments for top posts (comment_count descending)
                top_posts = sorted(raw_posts, key=lambda p: p.get("comment_count") or 0, reverse=True)[:5]
                for post in top_posts:
                    async with _SEMAPHORE:
                        raw_comments = await mcp_client.call_tool(
                            "get_comments",
                            {"platform": platform.value, "post_id": post["post_id"], "limit": 50},
                        )
                        comments.extend(raw_comments)
                        await asyncio.sleep(settings.per_platform_delay_seconds)

                await asyncio.sleep(settings.per_platform_delay_seconds)
            except Exception as exc:
                logger.warning(
                    "searcher_platform_angle_failed",
                    platform=platform.value,
                    keyword=keyword,
                    error=str(exc),
                )

    return posts, comments


async def searcher_node(state: GraphState) -> GraphState:
    """Execute all (platform × keyword_group) searches concurrently."""
    plan = state["current_plan"]
    if plan is None:
        raise ValueError("searcher_node called without a current_plan")

    logger.info("searcher_node_start", platforms=plan.target_platforms, angles=len(plan.keyword_groups))

    start_time = datetime.now(tz=timezone.utc)
    mcp_client = get_mcp_client()

    tasks = [
        _search_platform_angle(
            mcp_client,
            platform,
            kg.keywords,
            plan.expected_post_count_per_platform,
        )
        for platform in plan.target_platforms
        for kg in plan.keyword_groups
    ]

    results = await asyncio.gather(*tasks, return_exceptions=True)

    all_posts: list = []
    all_comments: list = []
    for result in results:
        if isinstance(result, Exception):
            logger.error("searcher_task_failed", error=str(result))
            continue
        posts, comments = result
        all_posts.extend(posts)
        all_comments.extend(comments)

    elapsed_ms = (datetime.now(tz=timezone.utc) - start_time).total_seconds() * 1000

    # TODO: convert raw dicts to Post/Comment models via adapter
    corpus = RawCorpus(
        posts=all_posts,
        comments=all_comments,
        fetch_metadata=FetchMetadata(
            total_posts=len(all_posts),
            total_comments=len(all_comments),
            platforms_queried=plan.target_platforms,
            fetch_duration_ms=elapsed_ms,
        ),
    )

    logger.info(
        "searcher_node_done",
        posts=len(all_posts),
        comments=len(all_comments),
        elapsed_ms=elapsed_ms,
    )

    trace_event = TraceEvent(
        type=TraceEventType.TOOL_RESULT,
        payload={"posts": len(all_posts), "comments": len(all_comments)},
    )

    return {**state, "raw_corpus": corpus, "trace_events": state["trace_events"] + [trace_event]}
