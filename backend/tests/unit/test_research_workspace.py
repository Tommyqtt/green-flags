from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from greenflags.auth_readiness import PlatformAuthProbe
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


@pytest.mark.asyncio
async def test_workspace_rename_session_updates_listing(tmp_path) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic = await store.ensure_topic(session_id="session-rename", query="签证避雷")
    await store.record_message(
        session_id="session-rename",
        topic_id=topic.id,
        role="user",
        content="签证避雷",
    )

    assert await store.rename_session("session-rename", "  日本签证研究  ")

    sessions = await store.list_sessions()
    assert sessions[0]["title"] == "日本签证研究"
    assert not await store.rename_session("missing-session", "任意标题")


@pytest.mark.asyncio
async def test_workspace_persists_conversation_tree(tmp_path) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    topic = await store.ensure_topic(session_id="session-tree", query="签证避雷")
    await store.record_message(
        session_id="session-tree",
        topic_id=topic.id,
        role="user",
        content="签证避雷",
    )
    conversation = {
        "mapping": {
            "client-created-root": {
                "id": "client-created-root",
                "parent": None,
                "children": ["u1"],
                "message": None,
            },
            "u1": {
                "id": "u1",
                "parent": "client-created-root",
                "children": ["a1", "a2"],
                "message": {"role": "user", "content": "签证避雷"},
            },
            "a1": {
                "id": "a1",
                "parent": "u1",
                "children": [],
                "message": {"role": "assistant", "content": "first"},
            },
            "a2": {
                "id": "a2",
                "parent": "u1",
                "children": [],
                "message": {"role": "assistant", "content": "second"},
            },
        },
        "current_node": "a2",
    }

    assert await store.save_session_conversation("session-tree", conversation)
    detail = await store.get_session_detail("session-tree")
    assert detail is not None
    assert detail["conversation"]["current_node"] == "a2"
    assert set(detail["conversation"]["mapping"]["u1"]["children"]) == {"a1", "a2"}
    assert not await store.save_session_conversation("missing-session", conversation)


@pytest.mark.asyncio
async def test_workspace_persists_platform_auth_probe_without_cookie(tmp_path) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    probe = PlatformAuthProbe(
        platform="xhs",
        fingerprint="fingerprint",
        status="authenticated",
        credential_source="cookie",
        probed_at_mono=1.0,
        probed_at_utc=datetime.now(tz=UTC).isoformat(),
    )

    await store.save_platform_auth_probe(probe)

    assert await store.get_platform_auth_probe(platform="xhs", fingerprint="fingerprint") == probe


@pytest.mark.asyncio
async def test_workspace_auth_recovery_anchor_survives_prompt_rewrite(tmp_path, monkeypatch) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    monkeypatch.setattr(
        "greenflags.storage.research_workspace.get_settings",
        lambda: type("Settings", (), {"auth_recovery_attempt_ttl_hours": 24})(),
    )

    seeded = await store.seed_auth_recovery_anchor(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt="原始问题",
    )
    first = await store.claim_auth_recovery_attempt(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt="被改写的问题",
    )
    second = await store.claim_auth_recovery_attempt(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt="又一次改写",
    )
    exhausted = await store.claim_auth_recovery_attempt(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt="第三次改写",
    )

    assert seeded == "原始问题"
    assert first.canonical_original_prompt == "原始问题"
    assert (first.attempt, first.allowed) == (1, True)
    assert (second.attempt, second.allowed) == (2, True)
    assert exhausted.allowed is False
    assert exhausted.error_code == "auth_retry_exhausted"


@pytest.mark.asyncio
async def test_workspace_auth_recovery_malformed_timestamp_starts_fresh(tmp_path) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    key = store.logical_query_key(
        session_id="session", topic_id="topic", canonical_original_prompt="原始问题"
    )
    await store.init()
    async with store.connect() as db:
        await db.execute(
            """
            INSERT INTO auth_recovery_attempts(
                logical_query_key, attempt, canonical_original_prompt, updated_at_utc
            ) VALUES (?, ?, ?, ?)
            """,
            (key, 2, "原始问题", (datetime.now(tz=UTC) + timedelta(hours=1)).isoformat()),
        )
        await db.commit()

    claim = await store.claim_auth_recovery_attempt(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt="原始问题",
    )

    assert (claim.attempt, claim.allowed) == (1, True)


@pytest.mark.asyncio
async def test_workspace_auth_recovery_new_prompt_in_same_topic_gets_new_key(tmp_path) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")

    first_key = await store.seed_auth_recovery_anchor(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt="日本签证避坑",
    )
    second_key = await store.seed_auth_recovery_anchor(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt="租房合同避坑",
    )

    assert first_key == "日本签证避坑"
    assert second_key == "租房合同避坑"
    assert await store.resolve_auth_recovery_prompt(
        session_id="session", topic_id="topic"
    ) == "租房合同避坑"


@pytest.mark.asyncio
async def test_workspace_auth_recovery_expired_anchor_can_be_seeded_again(
    tmp_path, monkeypatch
) -> None:
    store = ResearchWorkspaceStore(tmp_path / "workspace.sqlite3")
    monkeypatch.setattr(
        "greenflags.storage.research_workspace.get_settings",
        lambda: type("Settings", (), {"auth_recovery_attempt_ttl_hours": 24})(),
    )
    prompt = "日本签证避坑"
    await store.seed_auth_recovery_anchor(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt=prompt,
    )
    key = store.logical_query_key(
        session_id="session", topic_id="topic", canonical_original_prompt=prompt
    )
    async with store.connect() as db:
        await db.execute(
            "UPDATE auth_recovery_attempts SET updated_at_utc=? WHERE logical_query_key=?",
            ((datetime.now(tz=UTC) - timedelta(hours=25)).isoformat(), key),
        )
        await db.commit()

    assert await store.seed_auth_recovery_anchor(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt=prompt,
    ) == prompt
    claim = await store.claim_auth_recovery_attempt(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt=prompt,
    )
    assert (claim.attempt, claim.allowed) == (1, True)
