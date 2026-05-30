"""
MediaCrawler adapter.

Bridges the MCP tool layer with the vendored MediaCrawler library.
This is the ONLY place in the codebase that imports from MediaCrawler directly.

PII rule: author IDs are SHA-256 hashed here before being returned upward.
Rate limiting is enforced here as a last line of defence.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
from pathlib import Path
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

# MediaCrawler lives in third_party/ relative to repo root
_MC_PATH = Path(__file__).parents[6] / "third_party" / "MediaCrawler"
if str(_MC_PATH) not in sys.path and _MC_PATH.exists():
    sys.path.insert(0, str(_MC_PATH))

_RATE_LIMIT_DELAY = float(os.getenv("PER_PLATFORM_DELAY_SECONDS", "3"))
_platform_locks: dict[str, asyncio.Lock] = {}


def _get_lock(platform: str) -> asyncio.Lock:
    if platform not in _platform_locks:
        _platform_locks[platform] = asyncio.Lock()
    return _platform_locks[platform]


def _hash_user_id(user_id: str) -> str:
    return hashlib.sha256(user_id.encode()).hexdigest()


def _sanitize_post(raw: dict, platform: str) -> dict:
    """Normalize and hash a raw MediaCrawler post dict."""
    return {
        "platform": platform,
        "post_id": raw.get("note_id") or raw.get("id") or raw.get("post_id", ""),
        "title": raw.get("title") or raw.get("desc", ""),
        "content": raw.get("desc") or raw.get("content", ""),
        "author_pseudonym": raw.get("nickname") or raw.get("author_name", "匿名"),
        "author_id_hash": _hash_user_id(str(raw.get("user_id") or raw.get("uid", ""))),
        "upvotes": raw.get("liked_count") or raw.get("voteup_count"),
        "comment_count": raw.get("comment_count"),
        "created_at": None,  # TODO: parse platform-specific date strings
        "url": raw.get("note_url") or raw.get("share_url") or raw.get("url", ""),
        "images": raw.get("image_list") or [],
    }


def _sanitize_comment(raw: dict, platform: str, parent_post_id: str) -> dict:
    """Normalize and hash a raw MediaCrawler comment dict."""
    return {
        "platform": platform,
        "comment_id": raw.get("comment_id") or raw.get("id", ""),
        "parent_post_id": parent_post_id,
        "parent_comment_id": raw.get("parent_comment_id"),
        "content": raw.get("content") or raw.get("text", ""),
        "author_pseudonym": raw.get("nickname") or raw.get("author_name", "匿名"),
        "upvotes": raw.get("sub_comment_count") or raw.get("upvote_count"),
        "created_at": None,
    }


class MediaCrawlerAdapter:
    """Async adapter over MediaCrawler's platform-specific crawlers."""

    async def ping(self, platform: str) -> bool:
        """Return True if the platform crawler is reachable (cookies loaded)."""
        # TODO (Phase 2): attempt a minimal MediaCrawler search and check for no auth error
        return _MC_PATH.exists()

    async def search(self, platform: str, keyword: str, limit: int = 20, **kwargs: Any) -> list[dict]:
        """Search a platform and return sanitized post dicts."""
        lock = _get_lock(platform)
        async with lock:
            try:
                raw_posts = await self._raw_search(platform, keyword, limit, **kwargs)
                await asyncio.sleep(_RATE_LIMIT_DELAY)
                return [_sanitize_post(p, platform) for p in raw_posts]
            except Exception as exc:
                logger.warning("mediacrawler_search_failed", platform=platform, keyword=keyword, error=str(exc))
                return []

    async def get_post_detail(self, platform: str, post_id: str) -> dict | None:
        """Fetch full post content."""
        lock = _get_lock(platform)
        async with lock:
            try:
                raw = await self._raw_post_detail(platform, post_id)
                await asyncio.sleep(_RATE_LIMIT_DELAY)
                return _sanitize_post(raw, platform) if raw else None
            except Exception as exc:
                logger.warning("mediacrawler_post_detail_failed", platform=platform, post_id=post_id, error=str(exc))
                return None

    async def get_comments(self, platform: str, post_id: str, limit: int = 50) -> list[dict]:
        """Fetch comments for a post."""
        lock = _get_lock(platform)
        async with lock:
            try:
                raw_comments = await self._raw_get_comments(platform, post_id, limit)
                await asyncio.sleep(_RATE_LIMIT_DELAY)
                return [_sanitize_comment(c, platform, post_id) for c in raw_comments]
            except Exception as exc:
                logger.warning("mediacrawler_comments_failed", platform=platform, post_id=post_id, error=str(exc))
                return []

    # ── Internal raw calls (Phase 2: replace stubs with real MediaCrawler calls) ──

    async def _raw_search(self, platform: str, keyword: str, limit: int, **kwargs: Any) -> list[dict]:
        """
        TODO (Phase 2): import MediaCrawler crawler and call its search method.

        Example for XHS:
            from media.xhs_crawler import XhsCrawler
            crawler = XhsCrawler()
            return await crawler.search(keyword=keyword, page_size=limit)
        """
        logger.info("mediacrawler_stub_search", platform=platform, keyword=keyword)
        return []  # stub — returns empty until Phase 2

    async def _raw_post_detail(self, platform: str, post_id: str) -> dict | None:
        """TODO (Phase 2): call MediaCrawler get_note_detail or equivalent."""
        return None

    async def _raw_get_comments(self, platform: str, post_id: str, limit: int) -> list[dict]:
        """TODO (Phase 2): call MediaCrawler get_comments."""
        return []


_adapter: MediaCrawlerAdapter | None = None


def get_adapter() -> MediaCrawlerAdapter:
    global _adapter
    if _adapter is None:
        _adapter = MediaCrawlerAdapter()
    return _adapter
