"""Workspace persistence tests for platform auth readiness and recovery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from greenflags.auth_readiness import PlatformAuthProbe
from greenflags.storage.research_workspace import ResearchWorkspaceStore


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
async def test_workspace_auth_recovery_future_timestamp_starts_fresh(tmp_path) -> None:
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

    first_prompt = await store.seed_auth_recovery_anchor(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt="日本签证避坑",
    )
    second_prompt = await store.seed_auth_recovery_anchor(
        session_id="session",
        topic_id="topic",
        canonical_original_prompt="租房合同避坑",
    )

    assert first_prompt == "日本签证避坑"
    assert second_prompt == "租房合同避坑"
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
