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
from greenflags.auth_errors import AdapterCallError, raise_if_adapter_error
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
from greenflags.tools.mcp_client import close_mcp_client, get_mcp_client, mcp_client_use_lock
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
# Phase 2: XHS + Zhihu + Tieba are wired; Bilibili remains a stub.
_MCP_SEARCH_PLATFORMS = frozenset({Platform.XHS, Platform.ZHIHU, Platform.TIEBA, Platform.WEIBO})
# These platforms are Playwright-backed — batch all keywords into one browser session.
_BROWSER_BATCH_PLATFORMS = frozenset({Platform.XHS, Platform.ZHIHU, Platform.TIEBA, Platform.WEIBO})
# The MCP adapter implements detail-mode comment fetching for these MediaCrawler platforms.
_COMMENT_FETCH_PLATFORMS = frozenset({Platform.XHS, Platform.ZHIHU, Platform.TIEBA, Platform.WEIBO})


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
    parent_comment_id = raw.get("parent_comment_id")
    if parent_comment_id in (None, "", 0, "0"):
        parent_comment_id = None
    else:
        parent_comment_id = str(parent_comment_id)

    try:
        return Comment(
            platform=platform,
            comment_id=str(raw.get("comment_id") or raw.get("id") or ""),
            parent_post_id=str(raw.get("parent_post_id") or raw.get("note_id") or ""),
            parent_comment_id=parent_comment_id,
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


def _collect_plan_keywords(plan) -> list[str]:
    """Dedupe planner keywords in stable order."""
    seen: set[str] = set()
    keywords: list[str] = []
    for group in plan.keyword_groups:
        for keyword in group.keywords:
            normalized = keyword.strip()
            if normalized and normalized not in seen:
                seen.add(normalized)
                keywords.append(normalized)
    return keywords


def _cap_plan_keywords(keywords: list[str]) -> list[str]:
    cap = settings.mediacrawler_max_keywords_per_run
    if cap > 0:
        return keywords[:cap]
    return keywords


async def _fetch_comments_for_posts(
    mcp_client,
    platform: Platform,
    posts: list[Post],
    *,
    top_n: int | None = None,
    comment_limit: int | None = None,
) -> list[Comment]:
    comments: list[Comment] = []
    top_n = settings.mediacrawler_fetch_comments_top_n if top_n is None else top_n
    comment_limit = settings.mediacrawler_max_comments_per_note if comment_limit is None else comment_limit
    if top_n <= 0 or comment_limit <= 0:
        logger.info(
            "searcher_comments_skipped",
            platform=platform.value,
            reason="comment_fetch_disabled",
            top_n=top_n,
            comment_limit=comment_limit,
        )
        return comments
    if platform not in _COMMENT_FETCH_PLATFORMS:
        logger.info(
            "searcher_comments_skipped",
            platform=platform.value,
            reason="platform_comment_fetch_not_implemented",
        )
        return comments

    top_posts = sorted(posts, key=lambda p: p.comment_count or 0, reverse=True)[:top_n]
    logger.info(
        "searcher_comments_start",
        platform=platform.value,
        posts=len(top_posts),
        comment_limit=comment_limit,
    )

    # Warm the comment cache for all top posts in one Chrome launch before the
    # per-post get_comments loop (cache reads only; no extra browser per post).
    if platform in _BROWSER_BATCH_PLATFORMS:
        try:
            prefetch_result = await mcp_client.call_tool(
                "prefetch_comments",
                {
                    "platform": platform.value,
                    "post_ids": [p.post_id for p in top_posts],
                    "limit": comment_limit,
                },
            )
            raise_if_adapter_error(prefetch_result, platform=platform.value)
        except Exception as exc:
            raise_if_adapter_error(exc, platform=platform.value)
            logger.warning(
                "searcher_prefetch_comments_failed",
                platform=platform.value,
                error=str(exc),
            )

    for post in top_posts:
        async with _SEMAPHORE:
            try:
                raw_comments = await mcp_client.call_tool(
                    "get_comments",
                    {"platform": platform.value, "post_id": post.post_id, "limit": comment_limit},
                )
                raise_if_adapter_error(raw_comments, platform=platform.value)
                for raw in raw_comments:
                    comment = _to_comment(raw, platform)
                    if comment and comment.comment_id:
                        comments.append(comment)
            except Exception as exc:
                raise_if_adapter_error(exc, platform=platform.value)
                logger.warning(
                    "searcher_comments_failed",
                    platform=platform.value,
                    post_id=post.post_id,
                    error=str(exc),
                )
            await asyncio.sleep(settings.per_platform_delay_seconds)
    logger.info("searcher_comments_done", platform=platform.value, comments=len(comments))
    return comments


async def _search_platform_batch(
    mcp_client,
    platform: Platform,
    keywords: list[str],
    limit: int,
    plan,
    *,
    comment_top_n: int | None = None,
    comment_limit: int | None = None,
) -> tuple[list[Post], list[Comment]]:
    """Run all keywords for a browser-backed platform in one session."""
    keywords = _cap_plan_keywords(keywords)
    if not keywords:
        return [], []

    posts: list[Post] = []
    async with _SEMAPHORE:
        try:
            if platform == Platform.XHS:
                tool_name = "search_xhs_batch"
                tool_args = {
                    "keywords": keywords,
                    "limit": limit,
                    "sort": _search_sort(Platform.XHS, plan),
                }
            else:
                tool_name = f"search_{platform.value}_batch"
                tool_args = {"keywords": keywords, "limit_per_keyword": limit}
            raw_posts = await mcp_client.call_tool(tool_name, tool_args)
            raise_if_adapter_error(raw_posts, platform=platform.value)
            for raw in raw_posts:
                post = _to_post(raw, platform)
                if post and post.post_id:
                    posts.append(post)
            await asyncio.sleep(settings.per_platform_delay_seconds)
        except Exception as exc:
            raise_if_adapter_error(exc, platform=platform.value)
            logger.warning(
                "searcher_platform_batch_failed",
                platform=platform.value,
                keywords=keywords,
                error=str(exc),
            )
            return [], []

    posts = dedupe_posts(posts)
    comments = await _fetch_comments_for_posts(
        mcp_client,
        platform,
        posts,
        top_n=comment_top_n,
        comment_limit=comment_limit,
    )
    return posts, comments


async def _search_platform_angle(
    mcp_client,
    platform: Platform,
    keywords: list[str],
    limit: int,
    plan,
    *,
    comment_top_n: int | None = None,
    comment_limit: int | None = None,
) -> tuple[list[Post], list[Comment]]:
    """Run one (platform × keyword_group) search for lightweight (non-browser) platforms."""
    posts: list[Post] = []
    comments: list[Comment] = []

    for keyword in keywords:
        async with _SEMAPHORE:
            try:
                tool_name = f"search_{platform.value}"
                raw_posts = await mcp_client.call_tool(tool_name, {"keyword": keyword, "limit": limit})
                raise_if_adapter_error(raw_posts, platform=platform.value)

                batch_posts: list[Post] = []
                for raw in raw_posts:
                    post = _to_post(raw, platform)
                    if post and post.post_id:
                        batch_posts.append(post)
                        posts.append(post)

                batch_comments = await _fetch_comments_for_posts(
                    mcp_client,
                    platform,
                    batch_posts,
                    top_n=comment_top_n,
                    comment_limit=comment_limit,
                )
                comments.extend(batch_comments)
                await asyncio.sleep(settings.per_platform_delay_seconds)
            except Exception as exc:
                raise_if_adapter_error(exc, platform=platform.value)
                logger.warning(
                    "searcher_platform_angle_failed",
                    platform=platform.value,
                    keyword=keyword,
                    error=str(exc),
                )

    return posts, comments


async def searcher_node(state: GraphState) -> GraphState:
    """Execute platform searches (browser-backed platforms batched per session, others per keyword)."""
    plan = state["current_plan"]
    if plan is None:
        raise ValueError("searcher_node called without a current_plan")

    plan_keywords = _collect_plan_keywords(plan)
    capped_keywords = _cap_plan_keywords(plan_keywords)
    active_platforms = [p for p in plan.target_platforms if p in _MCP_SEARCH_PLATFORMS]
    skipped_platforms = [p.value for p in plan.target_platforms if p not in _MCP_SEARCH_PLATFORMS]
    deep_mode = bool(state.get("deep_mode"))
    comment_top_n = settings.mediacrawler_fetch_comments_top_n
    comment_limit = settings.mediacrawler_max_comments_per_note
    if deep_mode:
        comment_top_n = max(comment_top_n, 10)
        comment_limit = max(comment_limit, 50)
    logger.info(
        "searcher_node_start",
        platforms=plan.target_platforms,
        active_platforms=[p.value for p in active_platforms],
        skipped_platforms=skipped_platforms,
        angles=len(plan.keyword_groups),
        xhs_keywords_total=len(plan_keywords),
        xhs_keywords_used=len(capped_keywords),
        deep_mode=deep_mode,
        comment_top_n=comment_top_n,
        comment_limit=comment_limit,
    )

    start_time = datetime.now(tz=UTC)
    results = []
    async with mcp_client_use_lock():
        mcp_client = get_mcp_client()
        await mcp_client.connect()

        tasks = []
        try:
            for platform in active_platforms:
                if platform in _BROWSER_BATCH_PLATFORMS:
                    tasks.append(
                        _search_platform_batch(
                            mcp_client,
                            platform,
                            plan_keywords,
                            plan.expected_post_count_per_platform,
                            plan,
                            comment_top_n=comment_top_n,
                            comment_limit=comment_limit,
                        )
                    )
                else:
                    # Lightweight / API-backed platforms: per-keyword calls are fine
                    for kg in plan.keyword_groups:
                        tasks.append(
                            _search_platform_angle(
                                mcp_client,
                                platform,
                                kg.keywords,
                                plan.expected_post_count_per_platform,
                                plan,
                                comment_top_n=comment_top_n,
                                comment_limit=comment_limit,
                            )
                        )
    
    
            results = await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            await close_mcp_client()

    all_posts: list[Post] = []
    all_comments: list[Comment] = []
    for result in results:
        if isinstance(result, AdapterCallError):
            raise result
        if not isinstance(result, tuple):
            logger.error("searcher_task_failed", error=repr(result))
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
        payload={
            "posts": len(all_posts),
            "comments": len(all_comments),
            "comment_fetch_top_n": comment_top_n,
            "comment_fetch_limit": comment_limit,
            "deep_mode": deep_mode,
        },
    )

    return {**state, "raw_corpus": corpus, "trace_events": state["trace_events"] + [trace_event]}
