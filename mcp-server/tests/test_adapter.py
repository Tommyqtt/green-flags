"""Unit tests for the MediaCrawler adapter."""

import asyncio
import hashlib
import json
import stat

import pytest

from media_crawler_mcp.adapters.mediacrawler_adapter import (
    _hash_user_id,
    _sanitize_comment,
    _sanitize_post,
    get_adapter,
)
from media_crawler_mcp.auth_session_export import SessionExportError, export_session_cookie
from media_crawler_mcp.errors import AdapterError, AuthRejectedError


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


def test_sanitize_post_weibo_field_mapping():
    """Weibo jsonl rows use content/comments_count and MediaCrawler note_id."""
    raw = {
        "note_id": "wb001",
        "content": "日本签证避雷：材料一定要真实，代办说包过很危险。",
        "note_url": "https://m.weibo.cn/detail/123456",
        "nickname": "微博用户A",
        "user_id": "uid_wb_001",
        "liked_count": "31",
        "comments_count": "12",
        "create_date_time": "2026-06-01 12:00:00",
        "source_keyword": "日本签证避雷",
    }
    post = _sanitize_post(raw, "weibo")
    assert post["platform"] == "weibo"
    assert post["post_id"] == "wb001"
    assert post["title"].startswith("日本签证避雷")
    assert post["content"] == raw["content"]
    assert post["author_pseudonym"] == "微博用户A"
    assert post["upvotes"] == "31"
    assert post["comment_count"] == "12"
    assert post["url"] == "https://m.weibo.cn/detail/123456"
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


@pytest.mark.asyncio
async def test_adapter_search_weibo_wired(monkeypatch):
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    raw_posts = [
        {
            "note_id": "wb001",
            "content": "微博签证避雷经验",
            "note_url": "https://m.weibo.cn/detail/1",
            "nickname": "微博用户",
            "user_id": "uid_wb",
            "liked_count": "5",
            "comments_count": "2",
            "source_keyword": "日本签证避雷",
        }
    ]

    async def fake_run(*_args, **_kwargs) -> None:
        return None

    adapter = get_adapter()
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._run_weibo_crawler_unlocked",
        fake_run,
    )
    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._read_weibo_jsonl",
        lambda keywords, limit, **_kwargs: raw_posts[:limit],
    )
    monkeypatch.setattr("media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY", 0)

    results = await adapter.search("weibo", "日本签证避雷", limit=1)
    assert len(results) == 1
    assert results[0]["post_id"] == "wb001"
    assert results[0]["content"] == "微博签证避雷经验"
    assert results[0]["platform"] == "weibo"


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
    raw = {"comment_id": "c2", "content": "内容", "like_count": 0}
    c = _sanitize_comment(raw, "xhs", "p1")
    assert c["author_pseudonym"] == "匿名"
    assert c["upvotes"] == 0


@pytest.mark.parametrize(
    ("platform", "raw", "expected"),
    [
        (
            "zhihu",
            {
                "comment_id": "zh-c1",
                "content_id": "zh001",
                "content": "流水和在职证明要对齐",
                "user_nickname": "知乎用户",
                "like_count": 9,
                "publish_time": 1710000000,
            },
            {"parent_post_id": "zh001", "author_pseudonym": "知乎用户", "upvotes": 9},
        ),
        (
            "tieba",
            {
                "comment_id": "tb-c1",
                "note_id": "tb001",
                "content": "二楼补充了领区差异",
                "user_nickname": "贴吧用户",
                "like_count": 3,
                "publish_time": "2026-06-19",
            },
            {"parent_post_id": "tb001", "author_pseudonym": "贴吧用户", "upvotes": 3},
        ),
        (
            "weibo",
            {
                "comment_id": "wb-c1",
                "note_id": "wb001",
                "content": "评论里有人说被要求补流水",
                "nickname": "微博用户",
                "comment_like_count": "12",
                "create_date_time": "2026-06-19 12:00:00",
            },
            {"parent_post_id": "wb001", "author_pseudonym": "微博用户", "upvotes": "12"},
        ),
    ],
)
def test_sanitize_comment_platform_field_mapping(platform, raw, expected):
    c = _sanitize_comment(raw, platform, "fallback-post-id")
    assert c["platform"] == platform
    assert c["parent_post_id"] == expected["parent_post_id"]
    assert c["author_pseudonym"] == expected["author_pseudonym"]
    assert c["upvotes"] == expected["upvotes"]


@pytest.mark.parametrize(
    ("platform", "post_id", "row"),
    [
        ("zhihu", "zh001", {"content_id": "zh001", "comment_id": "c1", "content": "知乎评论"}),
        ("tieba", "tb001", {"note_id": "tb001", "comment_id": "c1", "content": "贴吧评论"}),
        ("weibo", "wb001", {"note_id": "wb001", "comment_id": "c1", "content": "微博评论"}),
    ],
)
def test_read_platform_comments_from_detail_jsonl(monkeypatch, tmp_path, platform, post_id, row):
    """Non-XHS platforms use detail_comments_*.jsonl with platform-specific parent ids."""
    import media_crawler_mcp.adapters.mediacrawler_adapter as adapter_mod

    jsonl_dir = tmp_path / "data" / platform / "jsonl"
    jsonl_dir.mkdir(parents=True)
    detail_file = jsonl_dir / "detail_comments_2026-06-19.jsonl"
    detail_file.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    monkeypatch.setattr(adapter_mod, "_MC_PATH", tmp_path)

    rows = adapter_mod._read_platform_comments_jsonl(platform, post_id, 10)
    assert rows == [row]


def test_lookup_zhihu_content_url_from_search_jsonl(monkeypatch, tmp_path):
    import media_crawler_mcp.adapters.mediacrawler_adapter as adapter_mod

    jsonl_dir = tmp_path / "data" / "zhihu" / "jsonl"
    jsonl_dir.mkdir(parents=True)
    row = {
        "content_id": "2047314966680806569",
        "content_url": "https://www.zhihu.com/question/1899032110699880732/answer/2047314966680806569",
    }
    (jsonl_dir / "search_contents_2026-06-19.jsonl").write_text(
        json.dumps(row, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(adapter_mod, "_MC_PATH", tmp_path)

    assert adapter_mod._lookup_zhihu_content_url("2047314966680806569") == row["content_url"]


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


@pytest.mark.parametrize(
    ("platform", "post_id", "lookup_post_id", "configure_name", "runner_name"),
    [
        (
            "zhihu",
            "zh001",
            "zh001",
            "_configure_zhihu_detail",
            "_run_zhihu_crawler_unlocked",
        ),
        ("tieba", "tb001", "tb001", "_configure_tieba_detail", "_run_tieba_crawler_unlocked"),
        ("weibo", "wb001", "wb001", "_configure_weibo_detail", "_run_weibo_crawler_unlocked"),
    ],
)
@pytest.mark.asyncio
async def test_ensure_platform_comments_cache_miss_runs_detail(
    monkeypatch,
    platform,
    post_id,
    lookup_post_id,
    configure_name,
    runner_name,
):
    import media_crawler_mcp.adapters.mediacrawler_adapter as adapter_mod

    read_calls: list[dict | None] = []
    configure_calls: list[tuple] = []
    run_calls: list[str] = []
    crawled_rows = [
        {
            "comment_id": f"{platform}-c1",
            "content_id" if platform == "zhihu" else "note_id": lookup_post_id,
            "content": "评论内容",
        }
    ]

    def fake_read(read_platform, read_post_id, limit, *, since_line_by_path=None):
        assert read_platform == platform
        assert read_post_id == lookup_post_id
        read_calls.append(since_line_by_path)
        return crawled_rows[:limit] if since_line_by_path is not None else []

    def fake_config(*args, **kwargs):
        configure_calls.append((args, kwargs))

    async def fake_run(phase: str):
        run_calls.append(phase)

    monkeypatch.setattr(adapter_mod, "_read_platform_comments_jsonl", fake_read)
    monkeypatch.setattr(adapter_mod, "_comment_jsonl_paths", lambda _platform: [])
    monkeypatch.setattr(adapter_mod, "_jsonl_line_count", lambda _path: 0)
    monkeypatch.setattr(adapter_mod, configure_name, fake_config)
    monkeypatch.setattr(adapter_mod, runner_name, fake_run)
    monkeypatch.setattr(
        adapter_mod,
        "_lookup_zhihu_content_url",
        lambda _post_id: "https://www.zhihu.com/question/1/answer/zh001",
    )

    rows = await adapter_mod._ensure_platform_comments_cached(platform, post_id, limit=3)
    assert rows == crawled_rows
    assert len(configure_calls) == 1
    assert len(run_calls) == 1


@pytest.mark.parametrize(
    ("platform", "row", "expected_upvotes"),
    [
        ("zhihu", {"comment_id": "c1", "content_id": "p1", "content": "知乎评论", "like_count": 2}, 2),
        ("tieba", {"comment_id": "c1", "note_id": "p1", "content": "贴吧评论", "like_count": 3}, 3),
        (
            "weibo",
            {"comment_id": "c1", "note_id": "p1", "content": "微博评论", "comment_like_count": "4"},
            "4",
        ),
    ],
)
@pytest.mark.asyncio
async def test_get_comments_non_xhs_uses_platform_prefetch(monkeypatch, platform, row, expected_upvotes):
    from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

    calls: list[tuple[str, str, int]] = []

    async def fake_ensure(read_platform, post_id, limit):
        calls.append((read_platform, post_id, limit))
        return [row]

    monkeypatch.setattr(
        "media_crawler_mcp.adapters.mediacrawler_adapter._ensure_platform_comments_cached",
        fake_ensure,
    )
    monkeypatch.setattr("media_crawler_mcp.adapters.mediacrawler_adapter._RATE_LIMIT_DELAY", 0)

    adapter = get_adapter()
    comments = await adapter.get_comments(platform, "p1", limit=5)
    assert calls == [(platform, "p1", 5)]
    assert len(comments) == 1
    assert comments[0]["upvotes"] == expected_upvotes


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
    monkeypatch.setattr(mod, "_AUTH_SESSION_DIR", tmp_path / "data" / "auth")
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


def test_platform_status_weibo_with_wb_saved_session(monkeypatch, tmp_path):
    """Weibo uses public key 'weibo' but MediaCrawler may store browser data under 'wb'."""
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    cookies_file = tmp_path / "browser_data" / "cdp_wb_user_data_dir" / "Default" / "Cookies"
    cookies_file.parent.mkdir(parents=True)
    cookies_file.write_bytes(b"sqlite-cookie-data")
    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.delenv("MEDIACRAWLER_WEIBO_COOKIE", raising=False)
    adapter = get_adapter()
    assert adapter.platform_status("weibo") == "ok"


@pytest.mark.asyncio
async def test_health_check_structure():
    """health_check returns all four platforms and a top-level status."""
    from media_crawler_mcp.server import health_check

    result = await health_check()
    assert "status" in result
    assert set(result["platforms"].keys()) == {"xhs", "zhihu", "tieba", "weibo", "bilibili"}
    assert result["platforms"]["bilibili"] == "stub"
    assert result["auth"]["bilibili"]["status"] == "stub"
    assert result["status"] in ("ok", "degraded")


@pytest.mark.asyncio
async def test_effective_auth_cookie_prefers_session_export(monkeypatch, tmp_path):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    auth_dir = tmp_path / "data" / "auth"
    auth_dir.mkdir(parents=True)
    session_file = auth_dir / "xhs_session.cookie"
    session_file.write_text("web_session=fresh", encoding="utf-8")

    monkeypatch.setattr(mod, "_AUTH_SESSION_DIR", auth_dir)
    monkeypatch.setattr(mod, "_has_saved_session", lambda _platform: False)
    monkeypatch.setenv("MEDIACRAWLER_XHS_COOKIE", "web_session=stale")

    assert mod._effective_auth_cookie("xhs") == "web_session=fresh"
    assert mod._auth_credential_source("xhs") == "session_export+cookie"


@pytest.mark.parametrize("platform,client_attr", [
    ("xhs", "xhs_client"),
    ("zhihu", "zhihu_client"),
    ("tieba", "tieba_client"),
    ("weibo", "wb_client"),
])
def test_read_crawler_cookie_header_reads_platform_client(platform, client_attr):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    fake_client = type("Client", (), {"headers": {"Cookie": f"{platform}=live"}})()
    fake_crawler = type("Crawler", (), {client_attr: fake_client})()

    assert mod._read_crawler_cookie_header(fake_crawler, platform) == f"{platform}=live"


@pytest.mark.parametrize("platform", ["xhs", "zhihu", "tieba", "weibo"])
@pytest.mark.asyncio
async def test_export_browser_auth_cookie_uses_client_header(monkeypatch, tmp_path, platform):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    client_attr = mod._PLATFORM_CLIENT_ATTRS[platform]
    auth_dir = tmp_path / "data" / "auth"
    monkeypatch.setattr(mod, "_AUTH_SESSION_DIR", auth_dir)
    monkeypatch.setattr(mod, "_REPO_ROOT", tmp_path)

    fake_client = type("Client", (), {"headers": {"Cookie": f"{platform}=live"}})()
    fake_crawler = type("Crawler", (), {client_attr: fake_client, "browser_context": None})()

    exported = await mod._export_browser_auth_cookie(fake_crawler, platform)

    assert exported.final_path.read_text(encoding="utf-8") == f"{platform}=live"
    assert (auth_dir / f"{platform}_session.cookie").read_text(encoding="utf-8") == f"{platform}=live"
    exported.commit()


def test_configure_xhs_prefers_session_export(monkeypatch, tmp_path):
    import config as mc_config

    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    auth_dir = tmp_path / "data" / "auth"
    auth_dir.mkdir(parents=True)
    (auth_dir / "xhs_session.cookie").write_text("web_session=fresh", encoding="utf-8")
    monkeypatch.setattr(mod, "_AUTH_SESSION_DIR", auth_dir)
    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.setattr(mod, "_cleanup_orphaned_cdp_browsers", lambda _platform: None)
    monkeypatch.setenv("MEDIACRAWLER_XHS_COOKIE", "web_session=stale")

    mod._configure_xhs(["避雷"], 10)

    assert mc_config.COOKIES == "web_session=fresh"
    assert mc_config.LOGIN_TYPE == "cookie"


@pytest.mark.parametrize("platform,configure_fn,env_var", [
    ("zhihu", "_configure_zhihu", "MEDIACRAWLER_ZHIHU_COOKIE"),
    ("tieba", "_configure_tieba", "MEDIACRAWLER_TIEBA_COOKIE"),
    ("weibo", "_configure_weibo", "MEDIACRAWLER_WEIBO_COOKIE"),
])
def test_configure_platform_prefers_session_export(monkeypatch, tmp_path, platform, configure_fn, env_var):
    import config as mc_config

    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    auth_dir = tmp_path / "data" / "auth"
    auth_dir.mkdir(parents=True)
    (auth_dir / f"{platform}_session.cookie").write_text(f"{platform}=fresh", encoding="utf-8")
    monkeypatch.setattr(mod, "_AUTH_SESSION_DIR", auth_dir)
    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.setenv(env_var, f"{platform}=stale")

    getattr(mod, configure_fn)(["避雷"], 10)

    assert mc_config.COOKIES == f"{platform}=fresh"
    assert mc_config.LOGIN_TYPE == "cookie"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("probe_result", "cookie", "expected_status"),
    [
        (True, "", "authenticated"),
        (False, "configured-cookie", "expired"),
        (False, "", "missing"),
    ],
)
async def test_check_auth_maps_active_probe_result(monkeypatch, tmp_path, probe_result, cookie, expected_status):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    async def fake_probe(_platform):
        return probe_result

    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.setattr(mod, "_AUTH_SESSION_DIR", tmp_path / "auth")
    monkeypatch.setattr(mod, "_probe_platform_session_unlocked", fake_probe)
    monkeypatch.setenv("MEDIACRAWLER_XHS_COOKIE", cookie)

    result = await get_adapter().check_auth("xhs", active=True)

    assert result["status"] == expected_status
    assert result["active"] is True


@pytest.mark.asyncio
async def test_check_auth_configured_only_does_not_probe(monkeypatch, tmp_path):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.setenv("MEDIACRAWLER_ZHIHU_COOKIE", "configured-cookie")

    result = await get_adapter().check_auth("zhihu", active=False)

    assert result["status"] == "configured"
    assert result["active"] is False
    assert result["credential_source"] == "cookie"


@pytest.mark.asyncio
async def test_login_qrcode_validates_and_commits_export(monkeypatch, tmp_path):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    calls: list[str] = []

    class FakeExport:
        def commit(self):
            calls.append("commit")

        def rollback(self):
            calls.append("rollback")

    async def fake_login(platform):
        calls.append(f"login:{platform}")
        return FakeExport()

    async def fake_probe(platform):
        calls.append(f"probe:{platform}")
        return True

    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.setattr(mod, "_login_platform_qrcode_unlocked", fake_login)
    monkeypatch.setattr(mod, "_probe_platform_session_unlocked", fake_probe)

    result = await get_adapter().login_qrcode("weibo")

    assert result["status"] == "authenticated"
    assert calls == ["login:weibo", "probe:weibo", "commit"]


@pytest.mark.asyncio
async def test_login_qrcode_rejects_missing_export(monkeypatch, tmp_path):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    calls: list[str] = []

    async def fake_login(platform):
        calls.append(f"login:{platform}")
        return None

    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.setattr(mod, "_login_platform_qrcode_unlocked", fake_login)

    result = await get_adapter().login_qrcode("weibo")

    assert result["status"] == "expired"
    assert calls == ["login:weibo"]


def test_platform_status_prefers_exported_session_over_environment(monkeypatch, tmp_path):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    auth_dir = tmp_path / "data" / "auth"
    auth_dir.mkdir(parents=True)
    (auth_dir / "xhs_session.cookie").write_text("fresh-session", encoding="utf-8")
    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.setattr(mod, "_AUTH_SESSION_DIR", auth_dir)
    monkeypatch.setenv("MEDIACRAWLER_XHS_COOKIE", "stale-environment-cookie")

    assert get_adapter().platform_status("xhs") == "ok"
    assert mod._effective_auth_cookie("xhs") == "fresh-session"


@pytest.mark.asyncio
async def test_check_auth_returns_busy_when_platform_lock_times_out(monkeypatch, tmp_path):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    lock = asyncio.Lock()
    await lock.acquire()
    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.setattr(mod, "_get_lock", lambda _platform: lock)
    monkeypatch.setenv("AUTH_BROWSER_LOCK_TIMEOUT_SECONDS", "0.01")
    try:
        result = await get_adapter().check_auth("xhs", active=True)
    finally:
        lock.release()

    assert result["status"] == "busy"
    assert result["retryable"] is True


@pytest.mark.asyncio
async def test_search_auth_rejection_is_typed_not_empty(monkeypatch):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    async def reject(*_args, **_kwargs):
        raise RuntimeError("401 unauthorized: please login")

    monkeypatch.setattr(get_adapter(), "_raw_search_batch", reject)
    monkeypatch.setattr(mod, "_RATE_LIMIT_DELAY", 0)

    with pytest.raises(AuthRejectedError) as error:
        await get_adapter().search_batch("xhs", ["避雷"])

    assert error.value.classification == "auth_rejected"
    assert error.value.platform == "xhs"


@pytest.mark.asyncio
async def test_search_xhs_form_failed_is_auth_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    async def reject(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("form failed")

    monkeypatch.setattr(get_adapter(), "_raw_search_batch", reject)
    monkeypatch.setattr(mod, "_RATE_LIMIT_DELAY", 0)

    with pytest.raises(AuthRejectedError) as error:
        await get_adapter().search_batch("xhs", ["避雷"])

    assert error.value.classification == "auth_rejected"
    assert error.value.platform == "xhs"


@pytest.mark.asyncio
async def test_search_non_xhs_form_failed_is_upstream_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    async def reject(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("form failed")

    monkeypatch.setattr(get_adapter(), "_raw_search_batch", reject)
    monkeypatch.setattr(mod, "_RATE_LIMIT_DELAY", 0)

    with pytest.raises(AdapterError) as error:
        await get_adapter().search_batch("zhihu", ["避雷"])

    assert not isinstance(error.value, AuthRejectedError)
    assert error.value.classification == "upstream"
    assert error.value.platform == "zhihu"


@pytest.mark.asyncio
async def test_search_upstream_failure_is_typed_not_empty(monkeypatch):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    async def fail(*_args, **_kwargs):
        raise RuntimeError("upstream response was malformed")

    monkeypatch.setattr(get_adapter(), "_raw_search_batch", fail)
    monkeypatch.setattr(mod, "_RATE_LIMIT_DELAY", 0)

    with pytest.raises(AdapterError) as error:
        await get_adapter().search_batch("xhs", ["避雷"])

    assert error.value.classification == "upstream"
    assert error.value.retryable is True


@pytest.mark.asyncio
async def test_login_qrcode_surfaces_session_export_error_code(monkeypatch, tmp_path):
    import media_crawler_mcp.adapters.mediacrawler_adapter as mod

    async def fail_export(_platform):
        raise SessionExportError("export_dir_unsafe", "unsafe session directory")

    monkeypatch.setattr(mod, "_MC_PATH", tmp_path)
    monkeypatch.setattr(mod, "_login_platform_qrcode_unlocked", fail_export)

    result = await get_adapter().login_qrcode("xhs")

    assert result["status"] == "probe_failed"
    assert result["code"] == "export_dir_unsafe"


def test_secure_export_happy_path_and_mode(tmp_path):
    exported = export_session_cookie(tmp_path, "xhs", "web_session=fresh")

    assert exported.final_path.read_text(encoding="utf-8") == "web_session=fresh"
    assert stat.S_IMODE(exported.final_path.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "data").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "data" / "auth").stat().st_mode) == 0o700
    exported.commit()
    assert not exported.backup_path.exists()


def test_secure_export_rolls_back_to_this_transaction_backup(tmp_path):
    auth_dir = tmp_path / "data" / "auth"
    auth_dir.mkdir(parents=True)
    final_path = auth_dir / "xhs_session.cookie"
    final_path.write_text("web_session=prior", encoding="utf-8")

    exported = export_session_cookie(tmp_path, "xhs", "web_session=fresh")
    exported.rollback()

    assert final_path.read_text(encoding="utf-8") == "web_session=prior"


def test_secure_export_rejects_symlinked_auth_directory(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "data").symlink_to(target, target_is_directory=True)

    with pytest.raises(SessionExportError, match="trusted directory") as error:
        export_session_cookie(tmp_path, "xhs", "web_session=fresh")

    assert error.value.code == "export_dir_unsafe"


def test_secure_export_rejects_group_writable_auth_directory(tmp_path):
    auth_dir = tmp_path / "data" / "auth"
    auth_dir.mkdir(parents=True)
    auth_dir.chmod(0o770)

    with pytest.raises(SessionExportError) as error:
        export_session_cookie(tmp_path, "xhs", "web_session=fresh")

    assert error.value.code == "export_dir_unsafe"


def test_secure_export_removes_orphan_backup_without_restoring(tmp_path):
    auth_dir = tmp_path / "data" / "auth"
    auth_dir.mkdir(parents=True)
    orphan = auth_dir / "xhs_session.cookie.bak"
    orphan.write_text("web_session=old", encoding="utf-8")

    exported = export_session_cookie(tmp_path, "xhs", "web_session=fresh")

    assert exported.final_path.read_text(encoding="utf-8") == "web_session=fresh"
    assert exported.backup_published is False
    exported.rollback()
    assert not exported.final_path.exists()


def test_secure_export_pre_replace_failure_preserves_prior_final(monkeypatch, tmp_path):
    import media_crawler_mcp.auth_session_export as export_mod

    auth_dir = tmp_path / "data" / "auth"
    auth_dir.mkdir(parents=True)
    final_path = auth_dir / "xhs_session.cookie"
    final_path.write_text("web_session=prior", encoding="utf-8")
    real_write_temp = export_mod._write_temp
    calls = 0

    def fail_second_write(directory, prefix, data):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated write failure")
        return real_write_temp(directory, prefix, data)

    monkeypatch.setattr(export_mod, "_write_temp", fail_second_write)

    with pytest.raises(OSError, match="simulated write failure"):
        export_session_cookie(tmp_path, "xhs", "web_session=fresh")

    assert final_path.read_text(encoding="utf-8") == "web_session=prior"


def test_secure_export_readback_failure_restores_this_transaction_backup(
    monkeypatch, tmp_path
):
    import media_crawler_mcp.auth_session_export as export_mod

    auth_dir = tmp_path / "data" / "auth"
    auth_dir.mkdir(parents=True)
    final_path = auth_dir / "xhs_session.cookie"
    final_path.write_text("web_session=prior", encoding="utf-8")
    prior_hash = hashlib.sha256(b"web_session=prior").hexdigest()
    hashes = iter(("mismatch", prior_hash))
    monkeypatch.setattr(export_mod, "_sha256_file", lambda _path: next(hashes))

    with pytest.raises(SessionExportError) as error:
        export_session_cookie(tmp_path, "xhs", "web_session=fresh")

    assert error.value.code == "export_readback_failed"
    assert final_path.read_text(encoding="utf-8") == "web_session=prior"


def test_secure_export_rollback_failure_is_terminal(monkeypatch, tmp_path):
    import media_crawler_mcp.auth_session_export as export_mod

    auth_dir = tmp_path / "data" / "auth"
    auth_dir.mkdir(parents=True)
    final_path = auth_dir / "xhs_session.cookie"
    final_path.write_text("web_session=prior", encoding="utf-8")
    exported = export_session_cookie(tmp_path, "xhs", "web_session=fresh")

    monkeypatch.setattr(export_mod.os, "replace", lambda *_args: (_ for _ in ()).throw(OSError("rollback failed")))

    with pytest.raises(SessionExportError) as error:
        exported.rollback()

    assert error.value.code == "export_rollback_failed"
