"""
TDD tests for Option A: batch comment prefetch for Zhihu / Tieba / Weibo.

Coverage:
  - _ensure_platform_comments_cached_batch:
      * one browser launch for N posts (vs N individual launches before)
      * resolves Zhihu URLs correctly
      * skips posts already in cache
      * returns all freshly-crawled comments
  - MediaCrawlerAdapter.prefetch_comments:
      * delegates to XHS batch path for XHS
      * delegates to new batch path for Zhihu / Tieba / Weibo
      * ignores unknown platforms gracefully
  - prefetch_comments MCP tool (server.py):
      * calls adapter.prefetch_comments and returns count
  - searcher uses prefetch_comments before per-post loop:
      * test_fetch_comments_calls_prefetch_for_browser_platforms
"""

from __future__ import annotations

import pytest


# ── Adapter: _ensure_platform_comments_cached_batch ───────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "configure_name", "runner_name", "post_ids", "rows"),
    [
        (
            "zhihu",
            "_configure_zhihu_detail",
            "_run_zhihu_crawler_unlocked",
            ["zh001", "zh002"],
            [
                {"comment_id": "c1", "content_id": "zh001", "content": "知乎评论1"},
                {"comment_id": "c2", "content_id": "zh002", "content": "知乎评论2"},
            ],
        ),
        (
            "tieba",
            "_configure_tieba_detail",
            "_run_tieba_crawler_unlocked",
            ["tb001", "tb002"],
            [
                {"comment_id": "c1", "note_id": "tb001", "content": "贴吧评论1"},
                {"comment_id": "c2", "note_id": "tb002", "content": "贴吧评论2"},
            ],
        ),
        (
            "weibo",
            "_configure_weibo_detail",
            "_run_weibo_crawler_unlocked",
            ["wb001", "wb002"],
            [
                {"comment_id": "c1", "note_id": "wb001", "content": "微博评论1"},
                {"comment_id": "c2", "note_id": "wb002", "content": "微博评论2"},
            ],
        ),
    ],
)
async def test_batch_prefetch_single_crawler_launch(
    monkeypatch, platform, configure_name, runner_name, post_ids, rows
):
    """The batch function must launch the crawler exactly once for all N posts."""
    import media_crawler_mcp.adapters.mediacrawler_adapter as adapter_mod

    configure_calls: list[tuple] = []
    run_calls: list[str] = []

    def fake_config(ids, max_comments):
        configure_calls.append((ids, max_comments))

    async def fake_run(phase: str):
        run_calls.append(phase)

    # _read_platform_comments_jsonl: first call per post (cache check) returns empty;
    # subsequent call (since_line_by_path set) returns matching rows.
    def fake_read(read_platform, read_post_id, limit, *, since_line_by_path=None):
        if since_line_by_path is None:
            return []
        return [r for r in rows if (
            r.get("content_id") == read_post_id if platform == "zhihu"
            else r.get("note_id") == read_post_id
        )][:limit]

    monkeypatch.setattr(adapter_mod, "_read_platform_comments_jsonl", fake_read)
    monkeypatch.setattr(adapter_mod, "_comment_jsonl_paths", lambda _p: [])
    monkeypatch.setattr(adapter_mod, "_jsonl_line_count", lambda _path: 0)
    monkeypatch.setattr(adapter_mod, "_line_counts_for_paths", lambda _paths: {})
    monkeypatch.setattr(adapter_mod, configure_name, fake_config)
    monkeypatch.setattr(adapter_mod, runner_name, fake_run)
    monkeypatch.setattr(
        adapter_mod,
        "_lookup_zhihu_content_url",
        lambda pid: f"https://www.zhihu.com/question/1/answer/{pid}",
    )

    result = await adapter_mod._ensure_platform_comments_cached_batch(
        platform, post_ids, limit=5
    )

    # Exactly one crawler launch regardless of how many posts
    assert len(run_calls) == 1, f"Expected 1 crawler run, got {len(run_calls)}"
    # configure received all IDs at once
    assert len(configure_calls) == 1
    called_ids = configure_calls[0][0]
    assert len(called_ids) == len(post_ids)
    # All comments are returned
    assert len(result) == len(rows)


@pytest.mark.asyncio
async def test_batch_prefetch_skips_already_cached_zhihu(monkeypatch):
    """Posts already in the jsonl cache must not trigger a crawler run."""
    import media_crawler_mcp.adapters.mediacrawler_adapter as adapter_mod

    run_calls: list[str] = []

    cached_rows = [
        {"comment_id": "c1", "content_id": "zh001", "content": "cached"},
        {"comment_id": "c2", "content_id": "zh002", "content": "cached2"},
    ]

    def fake_read(read_platform, read_post_id, limit, *, since_line_by_path=None):
        # Both posts are in cache
        return [r for r in cached_rows if r.get("content_id") == read_post_id][:limit]

    async def fail_run(phase: str):
        run_calls.append(phase)

    monkeypatch.setattr(adapter_mod, "_read_platform_comments_jsonl", fake_read)
    monkeypatch.setattr(adapter_mod, "_configure_zhihu_detail", lambda *a, **k: None)
    monkeypatch.setattr(adapter_mod, "_run_zhihu_crawler_unlocked", fail_run)

    result = await adapter_mod._ensure_platform_comments_cached_batch(
        "zhihu", ["zh001", "zh002"], limit=5
    )

    assert run_calls == [], "Crawler must not run when all posts are cached"
    assert len(result) == 2


@pytest.mark.asyncio
async def test_batch_prefetch_partial_cache_only_crawls_missing(monkeypatch):
    """Only uncached posts should be included in the detail crawl call."""
    import media_crawler_mcp.adapters.mediacrawler_adapter as adapter_mod

    cached = {"comment_id": "c1", "content_id": "zh001", "content": "cached"}
    fresh = {"comment_id": "c2", "content_id": "zh002", "content": "fresh"}
    configure_calls: list[list] = []

    def fake_read(read_platform, read_post_id, limit, *, since_line_by_path=None):
        # zh001 is cached; zh002 is not
        if read_post_id == "zh001":
            return [cached]
        if since_line_by_path is not None:
            return [fresh]
        return []

    def fake_config(ids, max_comments):
        configure_calls.append(list(ids))

    async def fake_run(phase: str):
        pass

    monkeypatch.setattr(adapter_mod, "_read_platform_comments_jsonl", fake_read)
    monkeypatch.setattr(adapter_mod, "_comment_jsonl_paths", lambda _p: [])
    monkeypatch.setattr(adapter_mod, "_jsonj_line_count", lambda _p: 0, raising=False)
    monkeypatch.setattr(adapter_mod, "_jsonl_line_count", lambda _path: 0)
    monkeypatch.setattr(adapter_mod, "_line_counts_for_paths", lambda _paths: {})
    monkeypatch.setattr(adapter_mod, "_configure_zhihu_detail", fake_config)
    monkeypatch.setattr(adapter_mod, "_run_zhihu_crawler_unlocked", fake_run)
    monkeypatch.setattr(
        adapter_mod,
        "_lookup_zhihu_content_url",
        lambda pid: f"https://www.zhihu.com/question/1/answer/{pid}",
    )

    result = await adapter_mod._ensure_platform_comments_cached_batch(
        "zhihu", ["zh001", "zh002"], limit=5
    )

    # Only zh002 should have been passed to the detail crawler
    assert len(configure_calls) == 1
    assert len(configure_calls[0]) == 1
    assert "zh002" in configure_calls[0][0]  # URL contains the id
    # Both comments returned (cached + freshly crawled)
    assert len(result) == 2


@pytest.mark.asyncio
async def test_batch_prefetch_zhihu_missing_url_skipped(monkeypatch):
    """Posts whose Zhihu URL cannot be resolved must be silently skipped."""
    import media_crawler_mcp.adapters.mediacrawler_adapter as adapter_mod

    configure_calls: list[list] = []
    run_calls: list[str] = []

    def fake_read(read_platform, read_post_id, limit, *, since_line_by_path=None):
        if read_post_id == "zh_with_url" and since_line_by_path is not None:
            return [{"comment_id": "c1", "content_id": "zh_with_url", "content": "ok"}]
        return []

    def fake_config(ids, max_comments):
        configure_calls.append(list(ids))

    async def fake_run(phase: str):
        run_calls.append(phase)

    monkeypatch.setattr(adapter_mod, "_read_platform_comments_jsonl", fake_read)
    monkeypatch.setattr(adapter_mod, "_comment_jsonl_paths", lambda _p: [])
    monkeypatch.setattr(adapter_mod, "_jsonl_line_count", lambda _path: 0)
    monkeypatch.setattr(adapter_mod, "_line_counts_for_paths", lambda _paths: {})
    monkeypatch.setattr(adapter_mod, "_configure_zhihu_detail", fake_config)
    monkeypatch.setattr(adapter_mod, "_run_zhihu_crawler_unlocked", fake_run)
    monkeypatch.setattr(
        adapter_mod,
        "_lookup_zhihu_content_url",
        # zh_no_url cannot be resolved
        lambda pid: None if pid == "zh_no_url" else f"https://www.zhihu.com/answer/{pid}",
    )

    result = await adapter_mod._ensure_platform_comments_cached_batch(
        "zhihu", ["zh_with_url", "zh_no_url"], limit=5
    )

    assert len(run_calls) == 1
    assert len(configure_calls[0]) == 1  # only the resolvable URL
    assert len(result) == 1


# ── Adapter.prefetch_comments ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_adapter_prefetch_comments_xhs_uses_xhs_path(monkeypatch):
    """For XHS, prefetch_comments must call _ensure_xhs_comments_cached."""
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    xhs_calls: list[tuple] = []
    batch_calls: list[tuple] = []

    async def fake_xhs_ensure(post_ids, limit):
        xhs_calls.append((list(post_ids), limit))
        return []

    async def fake_batch_ensure(platform, post_ids, limit):
        batch_calls.append((platform, list(post_ids), limit))
        return []

    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._ensure_xhs_comments_cached",
        fake_xhs_ensure,
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._ensure_platform_comments_cached_batch",
        fake_batch_ensure,
    )
    monkeypatch.setattr("media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY", 0)

    adapter = get_adapter()
    await adapter.prefetch_comments("xhs", ["p1", "p2"], limit=5)

    assert len(xhs_calls) == 1
    assert xhs_calls[0][0] == ["p1", "p2"]
    assert batch_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["zhihu", "tieba", "weibo"])
async def test_adapter_prefetch_comments_non_xhs_uses_batch_path(monkeypatch, platform):
    """For Zhihu/Tieba/Weibo, prefetch_comments must call the new batch function."""
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    batch_calls: list[tuple] = []

    async def fake_batch_ensure(plat, post_ids, limit):
        batch_calls.append((plat, list(post_ids), limit))
        return [{"comment_id": "c1", "content": "ok"}]

    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._ensure_platform_comments_cached_batch",
        fake_batch_ensure,
    )
    monkeypatch.setattr("media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY", 0)

    adapter = get_adapter()
    result = await adapter.prefetch_comments(platform, ["p1", "p2"], limit=7)

    assert batch_calls == [(platform, ["p1", "p2"], 7)]
    # fake_batch_ensure returns 1 row; prefetch_comments returns len(rows)
    assert result == 1


@pytest.mark.asyncio
async def test_adapter_prefetch_comments_unknown_platform(monkeypatch):
    """Unknown platform must return 0 and not raise."""
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    monkeypatch.setattr("media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY", 0)
    adapter = get_adapter()
    result = await adapter.prefetch_comments("bilibili", ["p1"], limit=5)
    assert result == 0


# ── MCP tool: prefetch_comments ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_prefetch_comments_tool(monkeypatch):
    """The MCP tool must call adapter.prefetch_comments and return a count dict."""
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter
    from media_crawler_mcp.server import mcp

    calls: list[tuple] = []

    async def fake_prefetch(platform, post_ids, limit):
        calls.append((platform, list(post_ids), limit))
        return 3

    adapter = get_adapter()
    monkeypatch.setattr(adapter, "prefetch_comments", fake_prefetch)
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter.get_adapter",
        lambda: adapter,
    )

    # Call the tool function directly (bypass FastMCP routing)
    tool = await mcp.get_tool("prefetch_comments")
    assert tool is not None, "prefetch_comments tool not registered in server"

    result = await tool.fn(platform="zhihu", post_ids=["p1", "p2", "p3"], limit=10)
    assert calls == [("zhihu", ["p1", "p2", "p3"], 10)]
    assert result["prefetched"] == 3
    assert result["platform"] == "zhihu"


# ── Searcher: prefetch_comments integration ───────────────────────────────────


async def test_fetch_comments_calls_prefetch_for_browser_platforms(monkeypatch):
    """
    For all browser-backed platforms (XHS/Zhihu/Tieba/Weibo), _fetch_comments_for_posts
    must call prefetch_comments once before the per-post get_comments loop.
    """
    from greenflags.agents.searcher import _fetch_comments_for_posts
    from greenflags.schemas import Platform, Post

    async def fake_sleep(_: float) -> None:
        pass

    monkeypatch.setattr("greenflags.agents.searcher.asyncio.sleep", fake_sleep)

    for platform in (Platform.XHS, Platform.ZHIHU, Platform.TIEBA, Platform.WEIBO):
        prefetch_calls: list[tuple] = []
        get_calls: list[tuple] = []

        class FakeClient:
            async def call_tool(self, tool_name: str, arguments: dict):
                if tool_name == "prefetch_comments":
                    prefetch_calls.append((arguments["platform"], arguments["post_ids"]))
                    return {"prefetched": len(arguments["post_ids"]), "platform": arguments["platform"]}
                # get_comments
                get_calls.append((tool_name, arguments["post_id"]))
                return [{"comment_id": f"c-{arguments['post_id']}", "parent_post_id": arguments["post_id"], "content": "x", "author_pseudonym": "u"}]

        posts = [
            Post(platform=platform, post_id=f"p{i}", title="t", content="c",
                 author_pseudonym="u", author_id_hash="h", comment_count=5,
                 url=f"https://example.com/p{i}")
            for i in range(3)
        ]
        client = FakeClient()
        comments = await _fetch_comments_for_posts(
            client, platform, posts, top_n=3, comment_limit=5
        )

        assert len(prefetch_calls) == 1, (
            f"Expected 1 prefetch call for {platform}, got {len(prefetch_calls)}"
        )
        assert sorted(prefetch_calls[0][1]) == ["p0", "p1", "p2"]
        assert prefetch_calls[0][0] == platform.value
        # per-post get_comments still runs (reads from cache after prefetch)
        assert len(get_calls) == 3
        assert len(comments) == 3
