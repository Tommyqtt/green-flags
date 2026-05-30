"""
Searcher Agent Node.

Responsibility: Execute the SearchPlan via MCP tools in parallel.
For each top-N post, also fetches comments (highest-leverage data source).

Concurrency: max 4 parallel MCP calls, 1 req/3s per platform.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import structlog

from greenflags.agents.state import GraphState
from greenflags.config import get_settings
from greenflags.schemas import (
    Comment,
    FetchMetadata,
    Platform,
    Post,
    RawCorpus,
    TraceEvent,
    TraceEventType,
)
from greenflags.tools.mcp_client import get_mcp_client
from greenflags.tools.relevance import (
    dedupe_comments,
    dedupe_posts,
    is_pitfall_query,
    rank_comments,
    rank_posts,
)

logger = structlog.get_logger(__name__)
settings = get_settings()

_SEMAPHORE = asyncio.Semaphore(settings.max_concurrent_mcp_calls)


def _parse_upvotes(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    multipliers = {"万": 10000, "w": 10000, "k": 1000}
    for suffix, factor in multipliers.items():
        if text.endswith(suffix):
            try:
                return int(float(text[:-1]) * factor)
            except ValueError:
                return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _to_post(raw: dict, platform: Platform) -> Post | None:
    try:
        return Post(
            platform=platform,
            post_id=str(raw.get("post_id") or raw.get("note_id") or raw.get("id") or ""),
            title=str(raw.get("title") or raw.get("desc") or "")[:500],
            content=str(raw.get("content") or raw.get("desc") or ""),
            author_pseudonym=str(raw.get("author_pseudonym") or raw.get("nickname") or "匿名"),
            author_id_hash=str(raw.get("author_id_hash") or raw.get("user_id") or ""),
            upvotes=_parse_upvotes(raw.get("upvotes") or raw.get("liked_count")),
            comment_count=_parse_upvotes(raw.get("comment_count")),
            created_at=raw.get("created_at"),
            url=str(raw.get("url") or raw.get("note_url") or raw.get("share_url") or ""),
            images=list(raw.get("images") or raw.get("image_list") or []),
        )
    except Exception as exc:
        logger.warning("searcher_post_parse_failed", error=str(exc), raw_keys=list(raw.keys()))
        return None


def _to_comment(raw: dict, platform: Platform) -> Comment | None:
    try:
        return Comment(
            platform=platform,
            comment_id=str(raw.get("comment_id") or raw.get("id") or ""),
            parent_post_id=str(raw.get("parent_post_id") or raw.get("note_id") or ""),
            parent_comment_id=raw.get("parent_comment_id"),
            content=str(raw.get("content") or raw.get("text") or ""),
            author_pseudonym=str(raw.get("author_pseudonym") or raw.get("nickname") or "匿名"),
            upvotes=_parse_upvotes(raw.get("upvotes") or raw.get("like_count")),
            created_at=raw.get("created_at"),
        )
    except Exception as exc:
        logger.warning("searcher_comment_parse_failed", error=str(exc))
        return None


def _search_sort(platform: Platform, plan) -> str:
    """Prefer general ranking for pitfall queries to reduce viral off-topic noise."""
    if plan and is_pitfall_query(plan.refined_intent, plan):
        return "general"
    return "general" if platform == Platform.XHS else "general"


async def _search_platform_angle(
    mcp_client,
    platform: Platform,
    keywords: list[str],
    limit: int,
    plan,
) -> tuple[list[Post], list[Comment]]:
    """Run one (platform × keyword_group) search and fetch comments for top posts."""
    posts: list[Post] = []
    comments: list[Comment] = []
    sort = _search_sort(platform, plan)

    for keyword in keywords:
        async with _SEMAPHORE:
            try:
                tool_name = f"search_{platform.value}"
                tool_args: dict = {"keyword": keyword, "limit": limit}
                if platform == Platform.XHS:
                    tool_args["sort"] = sort
                raw_posts = await mcp_client.call_tool(tool_name, tool_args)

                batch_posts: list[Post] = []
                for raw in raw_posts:
                    post = _to_post(raw, platform)
                    if post and post.post_id:
                        batch_posts.append(post)
                        posts.append(post)

                top_posts = sorted(batch_posts, key=lambda p: p.comment_count or 0, reverse=True)[:5]
                for post in top_posts:
                    async with _SEMAPHORE:
                        raw_comments = await mcp_client.call_tool(
                            "get_comments",
                            {"platform": platform.value, "post_id": post.post_id, "limit": 50},
                        )
                        for raw in raw_comments:
                            comment = _to_comment(raw, platform)
                            if comment and comment.comment_id:
                                comments.append(comment)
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

    start_time = datetime.now(tz=UTC)
    mcp_client = get_mcp_client()

    tasks = [
        _search_platform_angle(
            mcp_client,
            platform,
            kg.keywords,
            plan.expected_post_count_per_platform,
            plan,
        )
        for platform in plan.target_platforms
        for kg in plan.keyword_groups
    ]

    results = await asyncio.gather(*tasks, return_exceptions=True)

    all_posts: list[Post] = []
    all_comments: list[Comment] = []
    for result in results:
        if isinstance(result, Exception):
            logger.error("searcher_task_failed", error=str(result))
            continue
        posts, comments = result
        all_posts.extend(posts)
        all_comments.extend(comments)

    all_posts = dedupe_posts(all_posts)
    all_comments = dedupe_comments(all_comments)

    user_query = state["user_query"]
    all_posts = rank_posts(all_posts, user_query=user_query, plan=plan)
    all_comments = rank_comments(all_comments, user_query=user_query, plan=plan)

    elapsed_ms = (datetime.now(tz=UTC) - start_time).total_seconds() * 1000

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
