from __future__ import annotations

from datetime import UTC, datetime

import pytest

from greenflags.schemas import (
    Comment,
    FetchMetadata,
    FilteredCorpus,
    Platform,
    Post,
    RawCorpus,
)
from greenflags.storage.research_workspace import ResearchWorkspaceStore


@pytest.mark.asyncio
async def test_workspace_saves_topic_run_evidence_and_context(tmp_path) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    store.retention = "excerpt"
    topic = await store.ensure_topic(
        session_id="session-1",
        query="我想避雷留学中介退款",
    )
    await store.record_message(
        session_id="session-1",
        topic_id=topic.id,
        role="user",
        content="我想避雷留学中介退款",
    )
    run_id = await store.create_run(
        session_id="session-1",
        topic_id=topic.id,
        query="退款条款有什么坑",
        platforms=["xhs"],
        mode="research_run",
    )
    post = Post(
        platform=Platform.XHS,
        post_id="p1",
        title="退款避雷",
        content="用户提到合同里写了服务开始后不退费，后续沟通成本很高。",
        author_pseudonym="匿名用户",
        author_id_hash="hash",
        upvotes=12,
        comment_count=2,
        created_at=datetime.now(tz=UTC),
        url="https://example.com/p1",
    )
    comment = Comment(
        platform=Platform.XHS,
        comment_id="c1",
        parent_post_id="p1",
        content="一定要提前问清楚材料没递交之前是否能退。",
        author_pseudonym="评论用户",
        upvotes=3,
        created_at=datetime.now(tz=UTC),
    )
    raw = RawCorpus(
        posts=[post],
        comments=[comment],
        fetch_metadata=FetchMetadata(
            total_posts=1,
            total_comments=1,
            platforms_queried=[Platform.XHS],
            fetch_duration_ms=10,
        ),
    )
    filtered = FilteredCorpus(posts=[post], comments=[comment], decisions=[], retained_ratio=1.0)

    saved = await store.save_corpus(
        session_id="session-1",
        topic_id=topic.id,
        run_id=run_id,
        raw_corpus=raw,
        filtered_corpus=filtered,
        web_corpus=None,
    )
    await store.complete_run(run_id=run_id, report={"title": "退款避雷", "summary": "先看退款条款"})

    context = await store.build_context(session_id="session-1", topic_id=topic.id)

    assert saved == 2
    assert context.evidence_count == 2
    assert context.report_count == 1
    assert "退款避雷" in context.summary
    assert "材料没递交之前是否能退" in context.summary


@pytest.mark.asyncio
async def test_workspace_metadata_retention_omits_excerpts(tmp_path) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    store.retention = "metadata"
    topic = await store.ensure_topic(session_id="session-2", query="医美避雷")
    run_id = await store.create_run(
        session_id="session-2",
        topic_id=topic.id,
        query="医美避雷",
        platforms=["xhs"],
        mode="research_run",
    )
    post = Post(
        platform=Platform.XHS,
        post_id="p2",
        title="医美避雷",
        content="这段内容不应该进入上下文。",
        author_pseudonym="匿名用户",
        author_id_hash="hash",
        url="https://example.com/p2",
    )
    raw = RawCorpus(
        posts=[post],
        comments=[],
        fetch_metadata=FetchMetadata(
            total_posts=1,
            total_comments=0,
            platforms_queried=[Platform.XHS],
            fetch_duration_ms=10,
        ),
    )

    saved = await store.save_corpus(
        session_id="session-2",
        topic_id=topic.id,
        run_id=run_id,
        raw_corpus=raw,
        filtered_corpus=None,
        web_corpus=None,
    )
    context = await store.build_context(session_id="session-2", topic_id=topic.id)

    assert saved == 1
    assert context.evidence_count == 0
    assert "不应该进入上下文" not in context.summary


@pytest.mark.asyncio
async def test_workspace_delete_session_removes_related_data(tmp_path) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic = await store.ensure_topic(session_id="session-delete", query="租房避雷")
    await store.record_message(
        session_id="session-delete",
        topic_id=topic.id,
        role="user",
        content="租房避雷",
    )
    await store.create_run(
        session_id="session-delete",
        topic_id=topic.id,
        query="租房避雷",
        platforms=["xhs"],
        mode="research_run",
    )

    deleted_topics = await store.delete_session("session-delete")

    assert deleted_topics == [topic.id]
    assert await store.get_session_detail("session-delete") is None
    assert await store.list_sessions() == []
    assert await store.delete_session("session-delete") is None
