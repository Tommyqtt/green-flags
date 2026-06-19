"""Unit tests for the MediaCrawler adapter."""

import json

import pytest

from media_crawler_mcp.adapters.mediacrawler_adapter import (
    _hash_user_id,
    _sanitize_comment,
    _sanitize_post,
    get_adapter,
)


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

    async def fake_run(*_args, **_kwargs) -> None:
        return None

    adapter = get_adapter()
    monkeypatch.setenv("MEDIACRAWLER_MAX_KEYWORDS_PER_RUN", "0")
    monkeypatch.setenv("MEDIACRAWLER_MAX_POSTS_PER_KEYWORD", "0")
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._run_xhs_crawler_unlocked",
        fake_run,
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._read_xhs_jsonl",
        lambda keywords, limit, **_kwargs: raw_posts[:limit],
    )
    async def fake_ensure(_post_ids, _limit):
        return []

    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._ensure_xhs_comments_cached",
        fake_ensure,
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

    async def fake_run(*_args, **_kwargs) -> None:
        run_calls.append(1)
        return None

    adapter = get_adapter()
    monkeypatch.setenv("MEDIACRAWLER_MAX_KEYWORDS_PER_RUN", "0")
    monkeypatch.setenv("MEDIACRAWLER_MAX_POSTS_PER_KEYWORD", "0")
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._run_xhs_crawler_unlocked",
        fake_run,
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._read_xhs_jsonl",
        lambda keywords, limit, **_kwargs: raw_posts[: limit * len(keywords)],
    )
    async def fake_ensure(_post_ids, _limit):
        return []

    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._ensure_xhs_comments_cached",
        fake_ensure,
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
    results = await adapter.search("bilibili", "test", limit=5)
    assert results == []


def test_sanitize_post_tieba_field_mapping():
    """TiebaNote uses user_nickname, total_replay_num, note_url — not the XHS field names."""
    raw = {
        "note_id": "tb001",
        "title": "日本签证贴吧讨论",
        "desc": "大家都说很难办",
        "note_url": "https://tieba.baidu.com/p/12345678",
        "user_nickname": "贴吧用户A",
        "user_link": "https://tieba.baidu.com/home/main/?id=abc",
        "total_replay_num": 83,
        "publish_time": "2026-05-01",
        "tieba_name": "签证",
        "source_keyword": "日本签证避雷",
    }
    post = _sanitize_post(raw, "tieba")
    assert post["post_id"] == "tb001"
    assert post["title"] == "日本签证贴吧讨论"
    assert post["content"] == "大家都说很难办"
    assert post["author_pseudonym"] == "贴吧用户A"
    assert post["comment_count"] == 83
    assert post["upvotes"] is None  # Tieba posts have no public like count
    assert post["url"] == "https://tieba.baidu.com/p/12345678"
    assert post["platform"] == "tieba"
    assert len(post["author_id_hash"]) == 64


@pytest.mark.asyncio
async def test_adapter_search_tieba_wired(monkeypatch):
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    raw_posts = [
        {
            "note_id": "tb001",
            "title": "日本签证贴吧讨论",
            "desc": "被拒签了",
            "note_url": "https://tieba.baidu.com/p/12345678",
            "user_nickname": "贴吧用户",
            "total_replay_num": 42,
            "source_keyword": "日本签证避雷",
        }
    ]

    async def fake_run(*_args, **_kwargs) -> None:
        return None

    adapter = get_adapter()
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._run_tieba_crawler_unlocked",
        fake_run,
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._read_tieba_jsonl",
        lambda keywords, limit, **_kwargs: raw_posts[:limit],
    )
    monkeypatch.setattr("media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY", 0)

    results = await adapter.search("tieba", "日本签证避雷", limit=1)
    assert len(results) == 1
    assert results[0]["post_id"] == "tb001"
    assert results[0]["comment_count"] == 42
    assert results[0]["platform"] == "tieba"


def test_sanitize_post_zhihu_field_mapping():
    """Zhihu ZhihuContent.model_dump() uses different field names than XHS."""
    raw = {
        "content_id": "zh001",
        "title": "日本签证踩坑分享",
        "content_text": "我被拒签了，原因是...",
        "content_url": "https://www.zhihu.com/question/123/answer/456",
        "user_nickname": "知乎用户A",
        "user_id": "uid_zh_001",
        "voteup_count": 382,
        "comment_count": 47,
        "source_keyword": "日本签证避雷",
    }
    post = _sanitize_post(raw, "zhihu")
    assert post["post_id"] == "zh001"
    assert post["content"] == "我被拒签了，原因是..."
    assert post["author_pseudonym"] == "知乎用户A"
    assert post["upvotes"] == 382
    assert post["url"] == "https://www.zhihu.com/question/123/answer/456"
    assert post["platform"] == "zhihu"
    assert len(post["author_id_hash"]) == 64


@pytest.mark.asyncio
async def test_adapter_search_zhihu_wired(monkeypatch):
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    raw_posts = [
        {
            "content_id": "zh001",
            "title": "日本签证踩坑",
            "content_text": "被拒签了",
            "content_url": "https://www.zhihu.com/question/1/answer/1",
            "user_nickname": "知乎用户",
            "user_id": "uid_zh",
            "voteup_count": 100,
            "source_keyword": "日本签证避雷",
        }
    ]

    async def fake_run(*_args, **_kwargs) -> None:
        return None

    adapter = get_adapter()
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._run_zhihu_crawler_unlocked",
        fake_run,
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._read_zhihu_jsonl",
        lambda keywords, limit, **_kwargs: raw_posts[:limit],
    )
    monkeypatch.setattr("media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY", 0)

    results = await adapter.search("zhihu", "日本签证避雷", limit=1)
    assert len(results) == 1
    assert results[0]["post_id"] == "zh001"
    assert results[0]["content"] == "被拒签了"
    assert results[0]["platform"] == "zhihu"


def test_sanitize_comment_maps_like_count():
    raw = {
        "comment_id": "cmt001",
        "content": "踩坑了，签证被拒",
        "nickname": "用户A",
        "like_count": 42,
        "sub_comment_count": 3,  # this is reply count, not likes
        "parent_comment_id": None,
    }
    c = _sanitize_comment(raw, "xhs", "note001")
    assert c["comment_id"] == "cmt001"
    assert c["parent_post_id"] == "note001"
    assert c["upvotes"] == 42  # like_count, not sub_comment_count
    assert c["content"] == "踩坑了，签证被拒"
    assert c["platform"] == "xhs"


def test_sanitize_comment_missing_user():
    raw = {"comment_id": "c2", "content": "内容"}
    c = _sanitize_comment(raw, "xhs", "p1")
    assert c["author_pseudonym"] == "匿名"
    assert c["upvotes"] is None


def test_read_xhs_comments_from_detail_jsonl(monkeypatch, tmp_path):
    """Detail-mode crawls write detail_comments_*.jsonl, not search_comments_*.jsonl."""
    import media_crawler_mcp.adapters.mediacrawler_adapter as adapter_mod

    jsonl_dir = tmp_path / "data" / "xhs" / "jsonl"
    jsonl_dir.mkdir(parents=True)
    detail_file = jsonl_dir / "detail_comments_2026-06-04.jsonl"
    detail_file.write_text(
        json.dumps(
            {
                "note_id": "note_detail_1",
                "comment_id": "c1",
                "content": "评论内容",
                "nickname": "用户",
                "like_count": 2,
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(adapter_mod, "_MC_PATH", tmp_path)

    rows = adapter_mod._read_xhs_comments_jsonl("note_detail_1", 10)
    assert len(rows) == 1
    assert rows[0]["comment_id"] == "c1"


@pytest.mark.asyncio
async def test_get_comments_uses_cache(monkeypatch):
    """get_comments should return from cache without running the crawler."""
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    cached_rows = [
        {"comment_id": "c1", "note_id": "p1", "content": "避雷签证", "nickname": "用户", "like_count": 5},
        {"comment_id": "c2", "note_id": "p1", "content": "被拒了", "nickname": "用户2", "like_count": 2},
    ]
    run_calls: list[int] = []

    async def fake_run() -> None:
        run_calls.append(1)

    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._read_xhs_comments_jsonl",
        lambda post_id, limit: cached_rows[:limit],
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._run_xhs_crawler",
        fake_run,
    )
    monkeypatch.setattr("media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY", 0)

    adapter = get_adapter()
    comments = await adapter.get_comments("xhs", "p1", limit=2)
    assert len(comments) == 2
    assert run_calls == []  # crawler never called — cache hit
    assert comments[0]["upvotes"] == 5


@pytest.mark.asyncio
async def test_get_comments_fallback_crawl(monkeypatch):
    """When cache misses, get_comments runs the crawler and reads back."""
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    crawled_rows = [
        {"comment_id": "c3", "note_id": "p2", "content": "踩坑", "nickname": "X", "like_count": 1},
    ]
    run_calls: list[int] = []
    calls: list[int] = []

    # First call returns empty (cache miss), second call returns data (post-crawl)
    def fake_read_comments(post_id, limit):
        calls.append(1)
        return [] if len(calls) == 1 else crawled_rows[:limit]

    async def fake_ensure(post_ids, limit):
        run_calls.append(1)

    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._read_xhs_comments_jsonl",
        fake_read_comments,
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._ensure_xhs_comments_cached",
        fake_ensure,
    )
    monkeypatch.setattr("media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY", 0)

    adapter = get_adapter()
    comments = await adapter.get_comments("xhs", "p2", limit=5)
    assert run_calls == [1]  # prefetch ran once
    assert len(comments) == 1


@pytest.mark.asyncio
async def test_get_comments_no_token_returns_empty(monkeypatch):
    """If xsec_token cannot be found and cache is empty, return []."""
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._read_xhs_comments_jsonl",
        lambda post_id, limit: [],
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._lookup_xsec_token",
        lambda post_id: None,
    )
    monkeypatch.setattr("media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY", 0)

    adapter = get_adapter()
    result = await adapter.get_comments("xhs", "unknown_post", limit=5)
    assert result == []


# ── Health check ──────────────────────────────────────────────────────────────

def test_platform_status_stub_for_bilibili():
    """Bilibili is registered but not wired — must return 'stub', not 'ok'."""
    adapter = get_adapter()
    assert adapter.platform_status("bilibili") == "stub"


def test_platform_status_wired_with_cookie(monkeypatch, tmp_path):
    """A wired platform with a cookie env var set → 'ok'."""
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.setenv("MEDIACRAWLER_XHS_COOKIE", "some_cookie_value")
    adapter = get_adapter()
    assert adapter.platform_status("xhs") == "ok"


def test_platform_status_wired_no_auth(monkeypatch, tmp_path):
    """A wired platform with no cookie and no saved session → 'unavailable'."""
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.delenv("MEDIACRAWLER_XHS_COOKIE", raising=False)
    adapter = get_adapter()
    assert adapter.platform_status("xhs") == "unavailable"


def test_platform_status_wired_with_saved_session(monkeypatch, tmp_path):
    """A wired platform with a saved browser Cookies file → 'ok'."""
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    cookies_file = tmp_path / "browser_data" / "cdp_xhs_user_data_dir" / "Default" / "Cookies"
    cookies_file.parent.mkdir(parents=True)
    cookies_file.write_bytes(b"sqlite-cookie-data")
    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.delenv("MEDIACRAWLER_XHS_COOKIE", raising=False)
    adapter = get_adapter()
    assert adapter.platform_status("xhs") == "ok"


@pytest.mark.asyncio
async def test_health_check_structure():
    """health_check returns all four platforms and a top-level status."""
    from media_crawler_mcp.server import health_check

    result = await health_check()
    assert "status" in result
    assert set(result["platforms"].keys()) == {"xhs", "zhihu", "tieba", "bilibili"}
    assert result["platforms"]["bilibili"] == "stub"
    assert result["status"] in ("ok", "degraded")
