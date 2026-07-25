"""Unit tests for Searcher comment fetching."""

from __future__ import annotations

import pytest

from greenflags.agents.searcher import _fetch_comments_for_posts, _to_comment
from greenflags.auth_errors import AdapterCallError
from greenflags.schemas import Platform, Post


def _post(post_id: str, comment_count: int | None) -> Post:
    return Post(
        platform=Platform.XHS,
        post_id=post_id,
        title=f"post {post_id}",
        content="日本签证避雷材料和代办经验",
        author_pseudonym="用户",
        author_id_hash="hash",
        comment_count=comment_count,
        url=f"https://example.com/{post_id}",
    )


class FakeMCPClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, tool_name: str, arguments: dict):
        self.calls.append((tool_name, arguments))
        if tool_name == "prefetch_comments":
            return {"platform": arguments["platform"], "prefetched": len(arguments["post_ids"])}
        post_id = arguments["post_id"]
        return [
            {
                "comment_id": f"comment-{post_id}",
                "parent_post_id": post_id,
                "content": "评论里提到领区材料和流水细节非常关键",
                "author_pseudonym": "评论用户",
                "upvotes": 7,
            }
        ]


class BusyMCPClient(FakeMCPClient):
    async def call_tool(self, tool_name: str, arguments: dict):
        self.calls.append((tool_name, arguments))
        return {
            "platform": arguments["platform"],
            "phase": "comments",
            "classification": "busy",
            "retryable": True,
            "message": "platform browser busy",
            "credential_source": "session_export",
            "evidence": "",
        }


async def test_fetch_comments_for_xhs_top_posts(monkeypatch):
    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("greenflags.agents.searcher.asyncio.sleep", fake_sleep)

    client = FakeMCPClient()
    comments = await _fetch_comments_for_posts(
        client,
        Platform.XHS,
        [_post("low", 1), _post("high", 9), _post("none", None)],
        top_n=1,
        comment_limit=3,
    )

    assert len(comments) == 1
    assert comments[0].comment_id == "comment-high"
    assert comments[0].parent_post_id == "high"
    assert client.calls == [
        ("prefetch_comments", {"platform": "xhs", "post_ids": ["high"], "limit": 3}),
        ("get_comments", {"platform": "xhs", "post_id": "high", "limit": 3}),
    ]


@pytest.mark.asyncio
async def test_fetch_comments_propagates_typed_busy_instead_of_empty_success(monkeypatch):
    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("greenflags.agents.searcher.asyncio.sleep", fake_sleep)

    with pytest.raises(AdapterCallError) as error:
        await _fetch_comments_for_posts(
            BusyMCPClient(),
            Platform.XHS,
            [_post("p1", 10)],
            top_n=1,
            comment_limit=4,
        )

    assert error.value.classification == "busy"


def test_to_comment_treats_zero_parent_comment_id_as_none():
    comment = _to_comment(
        {
            "comment_id": "c1",
            "parent_post_id": "p1",
            "parent_comment_id": 0,
            "content": "一级评论",
            "author_pseudonym": "用户",
        },
        Platform.XHS,
    )

    assert comment is not None
    assert comment.parent_comment_id is None


async def test_fetch_comments_skips_unsupported_platform(monkeypatch):
    async def fail_sleep(_seconds: float) -> None:
        raise AssertionError("sleep should not run when comments are skipped")

    monkeypatch.setattr("greenflags.agents.searcher.asyncio.sleep", fail_sleep)

    client = FakeMCPClient()
    comments = await _fetch_comments_for_posts(
        client,
        Platform.BILIBILI,
        [_post("p1", 10)],
        top_n=5,
        comment_limit=20,
    )

    assert comments == []
    assert client.calls == []


async def test_fetch_comments_for_zhihu_tieba_weibo_xhs(monkeypatch):
    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("greenflags.agents.searcher.asyncio.sleep", fake_sleep)

    for platform in (Platform.ZHIHU, Platform.TIEBA, Platform.WEIBO, Platform.XHS):
        client = FakeMCPClient()
        comments = await _fetch_comments_for_posts(
            client,
            platform,
            [_post("p1", 10)],
            top_n=1,
            comment_limit=4,
        )

        assert len(comments) == 1
        assert comments[0].platform == platform
        # prefetch_comments must be called first (batch), then get_comments per-post
        assert client.calls == [
            ("prefetch_comments", {"platform": platform.value, "post_ids": ["p1"], "limit": 4}),
            ("get_comments", {"platform": platform.value, "post_id": "p1", "limit": 4}),
        ]


async def test_fetch_comments_respects_disabled_top_n(monkeypatch):
    async def fail_sleep(_seconds: float) -> None:
        raise AssertionError("sleep should not run when comments are skipped")

    monkeypatch.setattr("greenflags.agents.searcher.asyncio.sleep", fail_sleep)

    client = FakeMCPClient()
    comments = await _fetch_comments_for_posts(
        client,
        Platform.XHS,
        [_post("p1", 10)],
        top_n=0,
        comment_limit=20,
    )

    assert comments == []
    assert client.calls == []
