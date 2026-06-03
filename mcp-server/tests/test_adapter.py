"""Unit tests for the MediaCrawler adapter (stub behaviour)."""

import pytest

from media_crawler_mcp.adapters.mediacrawler_adapter import _hash_user_id, _sanitize_post


def test_user_id_hashing():
    h1 = _hash_user_id("user123")
    h2 = _hash_user_id("user123")
    assert h1 == h2
    assert len(h1) == 64  # SHA-256 hex
    assert h1 != "user123"


def test_sanitize_post_xhs():
    raw = {
        "note_id": "abc123",
        "title": "日本签证避雷",
        "desc": "内容",
        "nickname": "小红书用户A",
        "user_id": "uid001",
        "liked_count": 100,
        "comment_count": 25,
        "share_url": "https://xiaohongshu.com/abc",
    }
    post = _sanitize_post(raw, "xhs")
    assert post["post_id"] == "abc123"
    assert post["author_id_hash"] != "uid001"
    assert len(post["author_id_hash"]) == 64
    assert post["platform"] == "xhs"


def test_sanitize_post_xhs_note_url():
    raw = {
        "note_id": "abc123",
        "title": "日本签证避雷",
        "desc": "内容",
        "nickname": "用户",
        "user_id": "uid001",
        "note_url": "https://www.xiaohongshu.com/explore/abc123?xsec_token=xyz",
    }
    post = _sanitize_post(raw, "xhs")
    assert post["url"] == raw["note_url"]


@pytest.mark.asyncio
async def test_adapter_search_xhs_wired(monkeypatch):
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    raw_posts = [
        {
            "note_id": "abc123",
            "title": "日本签证避雷",
            "desc": "真实内容",
            "nickname": "用户",
            "user_id": "uid001",
            "note_url": "https://www.xiaohongshu.com/explore/abc123",
            "source_keyword": "日本签证避雷",
        }
    ]

    async def fake_run() -> None:
        return None

    adapter = get_adapter()
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._run_xhs_crawler",
        fake_run,
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._read_xhs_jsonl",
        lambda keywords, limit: raw_posts[:limit],
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY",
        0,
    )

    results = await adapter.search("xhs", "日本签证避雷", limit=1)
    assert len(results) == 1
    assert results[0]["content"] == "真实内容"
    assert results[0]["post_id"] == "abc123"


@pytest.mark.asyncio
async def test_adapter_search_xhs_batch_wired(monkeypatch):
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    raw_posts = [
        {
            "note_id": "abc123",
            "title": "日本签证避雷",
            "desc": "内容A",
            "nickname": "用户",
            "user_id": "uid001",
            "source_keyword": "日本签证避雷",
        },
        {
            "note_id": "def456",
            "title": "日签被拒",
            "desc": "内容B",
            "nickname": "用户2",
            "user_id": "uid002",
            "source_keyword": "日签被拒",
        },
    ]
    run_calls: list[int] = []

    async def fake_run() -> None:
        run_calls.append(1)
        return None

    adapter = get_adapter()
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._run_xhs_crawler",
        fake_run,
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._read_xhs_jsonl",
        lambda keywords, limit: raw_posts[: limit * len(keywords)],
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY",
        0,
    )

    results = await adapter.search_batch(
        "xhs",
        ["日本签证避雷", "日签被拒"],
        limit_per_keyword=1,
    )
    assert len(results) == 2
    assert run_calls == [1]


@pytest.mark.asyncio
async def test_adapter_unsupported_platform_returns_empty():
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    adapter = get_adapter()
    results = await adapter.search("zhihu", "test", limit=5)
    assert results == []
