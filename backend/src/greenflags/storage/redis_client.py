"""Redis client — task queue + response cache."""

from __future__ import annotations

import hashlib
import json

import redis.asyncio as aioredis
import structlog

from greenflags.config import get_settings

logger = structlog.get_logger(__name__)
settings = get_settings()

_pool: aioredis.ConnectionPool | None = None


def _get_pool() -> aioredis.ConnectionPool:
    global _pool
    if _pool is None:
        _pool = aioredis.ConnectionPool.from_url(settings.redis_url, decode_responses=True)
    return _pool


def get_redis() -> aioredis.Redis:
    return aioredis.Redis(connection_pool=_get_pool())


def _cache_key(
    *,
    query: str,
    platforms: list[str],
    session_id: str,
    topic_id: str,
    subject: str,
    router_version: str,
) -> str:
    raw = "\x1f".join(
        (
            session_id,
            topic_id,
            subject,
            router_version,
            query,
            ",".join(sorted(platforms)),
        )
    )
    return f"greenflags:cache:{hashlib.sha256(raw.encode()).hexdigest()}"


async def get_cached_report(
    *,
    query: str,
    platforms: list[str],
    session_id: str,
    topic_id: str,
    subject: str,
    router_version: str,
) -> dict | None:
    """Return cached report dict or None."""
    r = get_redis()
    key = _cache_key(
        query=query,
        platforms=platforms,
        session_id=session_id,
        topic_id=topic_id,
        subject=subject,
        router_version=router_version,
    )
    raw = await r.get(key)
    if raw:
        logger.debug("cache_hit", key=key)
        return json.loads(raw)
    return None


async def set_cached_report(
    *,
    query: str,
    platforms: list[str],
    session_id: str,
    topic_id: str,
    subject: str,
    router_version: str,
    report: dict,
) -> None:
    """Cache a report with configured TTL."""
    r = get_redis()
    key = _cache_key(
        query=query,
        platforms=platforms,
        session_id=session_id,
        topic_id=topic_id,
        subject=subject,
        router_version=router_version,
    )
    await r.setex(key, settings.cache_ttl_seconds, json.dumps(report, ensure_ascii=False))
    logger.debug("cache_set", key=key, ttl=settings.cache_ttl_seconds)


async def close_redis() -> None:
    """Close the shared pool before the event loop shuts down (avoids StreamWriter noise)."""
    global _pool
    if _pool is None:
        return
    try:
        await _pool.aclose()
    except (RuntimeError, OSError):
        pass
    _pool = None
