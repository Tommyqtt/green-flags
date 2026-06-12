"""Unit tests for the Embedder / semantic dedup node."""

from __future__ import annotations

import pytest

from greenflags.agents.embedder import _greedy_dedup, embedder_node
from greenflags.schemas import Comment, FilteredCorpus, Platform


def _comment(comment_id: str, content: str, upvotes: int | None = None) -> Comment:
    return Comment(
        platform=Platform.ZHIHU,
        comment_id=comment_id,
        parent_post_id="post-1",
        content=content,
        author_pseudonym=f"用户{comment_id}",
        upvotes=upvotes,
    )


def _state(comments: list[Comment]) -> dict:
    return {
        "user_query": "我想避雷办理日本签证",
        "session_id": "test-session",
        "iteration": 0,
        "current_plan": None,
        "plan_history": [],
        "raw_corpus": None,
        "filtered_corpus": FilteredCorpus(posts=[], comments=comments, decisions=[], retained_ratio=1.0),
        "report": None,
        "reflection": None,
        "should_loop": False,
        "trace_events": [],
    }


def test_greedy_dedup_prefers_higher_upvote_duplicate_and_restores_order():
    comments = [
        _comment("low", "低赞重复评论", upvotes=1),
        _comment("unique", "独特评论", upvotes=0),
        _comment("high", "高赞重复评论", upvotes=9),
    ]
    vectors = [
        [1.0, 0.0],
        [0.0, 1.0],
        [0.99, 0.01],
    ]

    kept = _greedy_dedup(comments, vectors, threshold=0.92)

    assert [comment.comment_id for comment in kept] == ["unique", "high"]


@pytest.mark.asyncio
async def test_embedder_node_dedups_and_tolerates_qdrant_failure(monkeypatch):
    comments = [
        _comment("a", "低价团强制购物，导游一直催买东西", upvotes=1),
        _comment("b", "低价团强制购物，导游一直催买东西", upvotes=5),
        _comment("c", "合同里自费项目没有写清楚", upvotes=2),
    ]

    async def fake_embed_texts(_texts):
        return [
            [1.0, 0.0],
            [0.99, 0.01],
            [0.0, 1.0],
        ]

    async def fail_upsert(_comments, _vectors):
        raise RuntimeError("qdrant unavailable")

    monkeypatch.setattr("greenflags.agents.embedder.embed_texts", fake_embed_texts)
    monkeypatch.setattr("greenflags.agents.embedder._upsert_best_effort", fail_upsert)

    result = await embedder_node(_state(comments))
    deduped = result["filtered_corpus"]

    assert [comment.comment_id for comment in deduped.comments] == ["b", "c"]
    assert result["trace_events"][-1].payload == {"dedup_input_comments": 3, "dedup_kept_comments": 2}


@pytest.mark.asyncio
async def test_embedder_node_passes_through_on_embedding_failure(monkeypatch):
    comments = [_comment("a", "低价团强制购物")]
    state = _state(comments)

    async def fail_embed_texts(_texts):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr("greenflags.agents.embedder.embed_texts", fail_embed_texts)

    result = await embedder_node(state)

    assert result is state
