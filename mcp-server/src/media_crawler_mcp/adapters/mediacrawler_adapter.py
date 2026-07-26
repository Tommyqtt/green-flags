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
import json
import logging
import os
import re
import signal
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

import structlog

from media_crawler_mcp.auth_session_export import (
    SessionExport,
    SessionExportError,
    export_session_cookie,
)
from media_crawler_mcp.errors import AdapterError, AuthRejectedError, BrowserBusyError

logger = structlog.get_logger(__name__)


# MediaCrawler lives in third_party/ relative to repo root
# mediacrawler_adapter.py → adapters → media_crawler_mcp → src → mcp-server → repo root
_REPO_ROOT = Path(__file__).resolve().parents[4]
_MC_PATH = _REPO_ROOT / "third_party" / "MediaCrawler"
if str(_MC_PATH) not in sys.path and _MC_PATH.exists():
    sys.path.insert(0, str(_MC_PATH))

_RATE_LIMIT_DELAY = float(os.getenv("PER_PLATFORM_DELAY_SECONDS", "3"))
_platform_locks: dict[str, asyncio.Lock] = {}
# One Chrome/CDP session at a time (XHS + Zhihu share ports and browser_data otherwise).
_crawler_browser_lock = asyncio.Lock()
_MEDIA_CRAWLER_FILTER_INSTALLED = False
_crawl_log_state: dict[str, Any] | None = None

_AUTH_COOKIE_DOMAINS: dict[str, tuple[str, ...]] = {
    "xhs": (".xiaohongshu.com",),
    "zhihu": (".zhihu.com",),
    "tieba": (".baidu.com",),
    "weibo": (".weibo.cn", ".weibo.com", ".sina.com.cn"),
}


def _env_flag(name: str, *, default: str = "true") -> bool:
    return os.getenv(name, default).lower() in ("1", "true", "yes")


def _comments_during_search_enabled() -> bool:
    """Fetch comments in the same browser session as keyword search (avoids a second Chrome)."""
    return _env_flag("MEDIACRAWLER_COMMENTS_DURING_SEARCH", default="false")


def _max_comments_per_note() -> int:
    return max(1, int(os.getenv("MEDIACRAWLER_MAX_COMMENTS_PER_NOTE", "20")))


def _browser_launch_timeout() -> int:
    return max(5, int(os.getenv("MEDIACRAWLER_BROWSER_LAUNCH_TIMEOUT", "60")))


def _auth_browser_lock_timeout() -> float:
    return max(0.1, float(os.getenv("AUTH_BROWSER_LOCK_TIMEOUT_SECONDS", "120")))


def _cdp_user_data_dir(platform: str) -> Path:
    alias = "wb" if platform == "weibo" else platform
    return (_MC_PATH / "browser_data" / f"cdp_{alias}_user_data_dir").resolve()


def _cleanup_orphaned_cdp_browsers(platform: str) -> None:
    """Kill orphaned project-owned CDP Chrome processes that lock MediaCrawler profiles."""
    if not _env_flag("MEDIACRAWLER_CLEAN_STALE_CDP", default="true"):
        return

    user_data_arg = f"--user-data-dir={_cdp_user_data_dir(platform)}"
    try:
        output = subprocess.check_output(["ps", "-axo", "pid=,ppid=,command="], text=True)
    except Exception as exc:
        logger.debug("mediacrawler_stale_cdp_scan_failed", platform=platform, error=str(exc))
        return

    for line in output.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) != 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        command = parts[2]
        if ppid != 1:
            continue
        if "--remote-debugging-port=" not in command or user_data_arg not in command:
            continue
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGTERM)
            logger.warning("mediacrawler_stale_cdp_browser_terminated", platform=platform, pid=pid, pgid=pgid)
        except ProcessLookupError:
            continue
        except Exception as exc:
            logger.debug("mediacrawler_stale_cdp_browser_terminate_failed", platform=platform, pid=pid, error=str(exc))


_AUTH_SESSION_DIR = _REPO_ROOT / "data" / "auth"


def _session_cookie_path(platform: str) -> Path:
    return _AUTH_SESSION_DIR / f"{platform}_session.cookie"


def _read_session_cookie(platform: str) -> str:
    path = _session_cookie_path(platform)
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8").strip()


def _effective_auth_cookie(platform: str) -> str:
    """Prefer cookies exported after the latest QR login over stale .env values."""
    session_cookie = _read_session_cookie(platform)
    if session_cookie:
        return session_cookie
    return os.getenv(_PLATFORM_COOKIE_ENV.get(platform, ""), "").strip()


def _apply_platform_login_config(mc_config: Any, platform: str) -> str:
    """Set MediaCrawler LOGIN_TYPE/COOKIES from session export or .env fallback."""
    cookie = _effective_auth_cookie(platform)
    mc_config.LOGIN_TYPE = "cookie" if cookie else "qrcode"
    mc_config.COOKIES = cookie
    return cookie


def _apply_cdp_headless(mc_config: Any) -> None:
    headless = os.getenv("MEDIACRAWLER_HEADLESS", "false").lower() in ("1", "true", "yes")
    if mc_config.LOGIN_TYPE == "qrcode":
        headless = False
    mc_config.HEADLESS = headless
    mc_config.CDP_HEADLESS = headless


def _auth_credential_source(platform: str) -> str:
    session_cookie = _read_session_cookie(platform)
    env_cookie = os.getenv(_PLATFORM_COOKIE_ENV.get(platform, ""), "").strip()
    saved_session = _has_saved_session(platform)
    parts: list[str] = []
    if session_cookie:
        parts.append("session_export")
    if env_cookie:
        parts.append("cookie")
    if saved_session:
        parts.append("saved_session")
    return "+".join(parts) if parts else "none"


class _MediaCrawlerPayloadFilter(logging.Filter):
    """Drop huge JSON payload lines from crawl logs (file + any console handlers)."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        noisy_markers = (
            "[XiaoHongShuCrawler.search] Search notes response:",
            "[XiaoHongShuCrawler.search] Note details:",
            "[store.xhs.update_xhs_note] xhs note:",
            "[store.xhs.update_xhs_note_comment] xhs note comment:",
            "[ZhiHuClient.get_note_by_keyword] Search result:",
            "[store.zhihu.update_zhihu_content] zhihu content:",
            "[store.zhihu.update_zhihu_note_comment] zhihu content comment:",
            "[store.weibo.update_weibo_note] weibo note",
            "[store.weibo.update_weibo_note_comment] Weibo note comment:",
            "[WeiboClient.get_note_by_keyword] Search result:",
            "[XiaoHongShuCrawler.get_notice_media] Crawling image mode is not enabled",
            "[XiaoHongShuCrawler.batch_get_note_comments] Crawling comment mode is not enabled",
            "[get_note_detail_async_task] Sleeping for",
            "[XiaoHongShuCrawler.get_comments] Sleeping for",
        )
        return not any(marker in message for marker in noisy_markers)


def _install_mediacrawler_payload_filter() -> None:
    global _MEDIA_CRAWLER_FILTER_INSTALLED
    mediacrawler_logger = logging.getLogger("MediaCrawler")
    if not _MEDIA_CRAWLER_FILTER_INSTALLED:
        mediacrawler_logger.addFilter(_MediaCrawlerPayloadFilter())
        _MEDIA_CRAWLER_FILTER_INSTALLED = True


def _begin_mediacrawler_run_log(platform: str, phase: str) -> Path:
    """Write MediaCrawler INFO progress to a per-run file; keep the terminal quiet."""
    global _crawl_log_state
    _install_mediacrawler_payload_filter()
    if _crawl_log_state is not None:
        _end_mediacrawler_run_log()

    log_dir = _REPO_ROOT / "data" / "logs" / "mediacrawler"
    log_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^\w\-]+", "_", phase)[:80].strip("_") or "crawl"
    log_path = log_dir / f"{platform}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{slug}.log"

    mc_logger = logging.getLogger("MediaCrawler")
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(name)s %(levelname)s (%(filename)s:%(lineno)d) - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    mc_logger.addHandler(file_handler)
    _crawl_log_state = {
        "file_handler": file_handler,
        "saved_propagate": mc_logger.propagate,
        "saved_level": mc_logger.level,
    }
    mc_logger.setLevel(logging.INFO)
    mc_logger.propagate = False
    logger.info("mediacrawler_run_log", platform=platform, path=str(log_path))
    return log_path


def _end_mediacrawler_run_log() -> None:
    global _crawl_log_state
    if _crawl_log_state is None:
        return
    mc_logger = logging.getLogger("MediaCrawler")
    file_handler = _crawl_log_state["file_handler"]
    mc_logger.removeHandler(file_handler)
    file_handler.close()
    mc_logger.propagate = _crawl_log_state["saved_propagate"]
    mc_logger.setLevel(_crawl_log_state["saved_level"])
    _crawl_log_state = None


def _zhihu_jsonl_diagnostics(keywords: list[str]) -> dict[str, Any]:
    """Summarize jsonl when a keyword search returns zero rows."""
    jsonl_dir = _MC_PATH / "data" / "zhihu" / "jsonl"
    if not jsonl_dir.is_dir():
        return {"jsonl_dir": str(jsonl_dir), "exists": False}

    today_file = jsonl_dir / f"search_contents_{date.today().isoformat()}.jsonl"
    if not today_file.exists():
        candidates = sorted(jsonl_dir.glob("search_contents_*.jsonl"), key=lambda p: p.stat().st_mtime)
        today_file = candidates[-1] if candidates else None
    if today_file is None or not today_file.exists():
        return {"jsonl_file": None, "total_rows": 0, "source_keywords": []}

    keyword_set = set(keywords)
    source_counts: dict[str, int] = {}
    matched = 0
    with today_file.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            src = row.get("source_keyword", "")
            source_counts[src] = source_counts.get(src, 0) + 1
            if src in keyword_set:
                matched += 1
    return {
        "jsonl_file": today_file.name,
        "total_rows": sum(source_counts.values()),
        "matched_rows": matched,
        "source_keywords": sorted(source_counts.keys()),
        "queried_keywords": keywords,
    }


def _get_lock(platform: str) -> asyncio.Lock:
    if platform not in _platform_locks:
        _platform_locks[platform] = asyncio.Lock()
    return _platform_locks[platform]


async def _acquire_lock(lock: asyncio.Lock, platform: str) -> None:
    try:
        await asyncio.wait_for(lock.acquire(), timeout=_auth_browser_lock_timeout())
    except TimeoutError as exc:
        raise BrowserBusyError(platform) from exc


class _PlatformBrowserLease:
    """Acquire platform then shared-browser locks, always releasing in reverse."""

    def __init__(self, platform: str, *, browser: bool) -> None:
        self.platform = platform
        self.browser = browser
        self.platform_lock = _get_lock(platform)
        self.platform_acquired = False
        self.browser_acquired = False

    async def __aenter__(self) -> None:
        await _acquire_lock(self.platform_lock, self.platform)
        self.platform_acquired = True
        if self.browser:
            try:
                await _acquire_lock(_crawler_browser_lock, self.platform)
                self.browser_acquired = True
            except Exception:
                self.platform_lock.release()
                self.platform_acquired = False
                raise

    async def __aexit__(self, *_args: Any) -> None:
        if self.browser_acquired:
            _crawler_browser_lock.release()
        if self.platform_acquired:
            self.platform_lock.release()


class _BrowserLease:
    """Acquire the shared browser lock with the same bounded busy contract."""

    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.acquired = False

    async def __aenter__(self) -> None:
        await _acquire_lock(_crawler_browser_lock, self.platform)
        self.acquired = True

    async def __aexit__(self, *_args: Any) -> None:
        if self.acquired:
            _crawler_browser_lock.release()


_AUTH_REJECTION_MARKERS = (
    "not logged in",
    "login required",
    "please login",
    "authentication required",
    "unauthorized",
    "forbidden",
    "cookie expired",
    "cookie invalid",
    "expired cookie",
    "invalid cookie",
    "session expired",
    "session invalid",
    "expired session",
    "invalid session",
    "login expired",
    "login invalid",
    "登录失效",
    "请登录",
    "未登录",
)

_XHS_AUTH_REJECTION_MARKERS = ("form failed",)


def _looks_like_auth_rejection(exc: Exception, *, platform: str | None = None) -> bool:
    message = str(exc).lower()
    if any(marker in message for marker in _AUTH_REJECTION_MARKERS):
        return True
    return platform == "xhs" and any(marker in message for marker in _XHS_AUTH_REJECTION_MARKERS)


def _auth_evidence(exc: Exception) -> str:
    """Expose only a bounded classification clue, never request headers/cookies."""
    message = str(exc).replace("\n", " ")
    return message[:200]


def _typed_adapter_error(*, platform: str, phase: str, exc: Exception) -> AdapterError:
    """Convert an upstream failure into a sanitized, transportable taxonomy."""

    lowered = str(exc).lower()
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        classification = "transport"
        message = "platform transport failed"
    elif any(marker in lowered for marker in ("429", "rate limit", "too many requests")):
        classification = "rate_limited"
        message = "platform rate limit reached"
    else:
        classification = "upstream"
        message = "platform upstream request failed"
    return AdapterError(
        platform=platform,
        phase=phase,
        classification=classification,
        retryable=True,
        message=message,
        credential_source=_auth_credential_source(platform),
        evidence=type(exc).__name__,
    )


def _hash_user_id(user_id: str) -> str:
    return hashlib.sha256(user_id.encode()).hexdigest()


def _first_present(*values: Any) -> Any:
    """Return the first value that is present, preserving valid falsy values like 0."""
    for value in values:
        if value is not None:
            return value
    return None


def _sanitize_post(raw: dict, platform: str) -> dict:
    """Normalize and hash a raw MediaCrawler post dict."""
    # Zhihu uses different field names from its ZhihuContent model_dump()
    if platform == "zhihu":
        return {
            "platform": platform,
            "post_id": raw.get("content_id", ""),
            "title": raw.get("title") or raw.get("desc", ""),
            "content": raw.get("content_text") or raw.get("desc", ""),
            "author_pseudonym": raw.get("user_nickname") or raw.get("nickname", "匿名"),
            "author_id_hash": _hash_user_id(str(raw.get("user_id", ""))),
            "upvotes": raw.get("voteup_count"),
            "comment_count": raw.get("comment_count"),
            "created_at": None,
            "url": raw.get("content_url") or raw.get("url", ""),
            "images": [],
        }
    # TiebaNote uses user_nickname (not nickname) and total_replay_num (not comment_count)
    if platform == "tieba":
        return {
            "platform": platform,
            "post_id": raw.get("note_id", ""),
            "title": raw.get("title", ""),
            "content": raw.get("desc") or raw.get("title", ""),
            "author_pseudonym": raw.get("user_nickname", "匿名"),
            "author_id_hash": _hash_user_id(str(raw.get("user_id") or raw.get("user_link", ""))),
            "upvotes": None,  # Tieba posts don't expose a public like count in search results
            "comment_count": raw.get("total_replay_num"),
            "created_at": raw.get("publish_time"),
            "url": raw.get("note_url", ""),
            "images": [],
        }
    if platform == "weibo":
        content = raw.get("content", "")
        return {
            "platform": platform,
            "post_id": raw.get("note_id", ""),
            "title": content[:80],
            "content": content,
            "author_pseudonym": raw.get("nickname", "匿名"),
            "author_id_hash": _hash_user_id(str(raw.get("user_id", ""))),
            "upvotes": raw.get("liked_count"),
            "comment_count": raw.get("comments_count"),
            "created_at": raw.get("create_date_time"),
            "url": raw.get("note_url", ""),
            "images": [],
        }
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


def _normalize_keywords(keywords: list[str] | str) -> list[str]:
    if isinstance(keywords, str):
        keywords = [keywords]
    return list(dict.fromkeys(k.strip() for k in keywords if k and k.strip()))


def _cap_keywords(keywords: list[str]) -> list[str]:
    """Limit keywords per browser session (0 = no cap)."""
    max_run = int(os.getenv("MEDIACRAWLER_MAX_KEYWORDS_PER_RUN", "0"))
    if max_run > 0:
        return keywords[:max_run]
    return keywords


def _cap_limit_per_keyword(limit_per_keyword: int) -> int:
    """Limit posts read per keyword (0 = no cap beyond the caller's limit)."""
    requested = max(1, int(limit_per_keyword))
    max_posts = int(os.getenv("MEDIACRAWLER_MAX_POSTS_PER_KEYWORD", "0"))
    if max_posts > 0:
        return min(requested, max_posts)
    return requested


def _search_contents_jsonl_path(platform: str) -> Path:
    return _MC_PATH / "data" / platform / "jsonl" / f"search_contents_{date.today().isoformat()}.jsonl"


def _comments_jsonl_path(platform: str, crawler_type: str) -> Path:
    return _MC_PATH / "data" / platform / "jsonl" / f"{crawler_type}_comments_{date.today().isoformat()}.jsonl"


def _jsonl_line_count(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open(encoding="utf-8") as handle:
        return sum(1 for _ in handle)


def _line_counts_for_paths(paths: list[Path]) -> dict[Path, int]:
    return {path: _jsonl_line_count(path) for path in paths}


def _comment_jsonl_paths(platform: str) -> list[Path]:
    """Return newest comment jsonl files for a platform across search/detail modes."""
    jsonl_dir = _MC_PATH / "data" / platform / "jsonl"
    if not jsonl_dir.is_dir():
        return []
    paths = list(jsonl_dir.glob("search_comments_*.jsonl")) + list(jsonl_dir.glob("detail_comments_*.jsonl"))
    return sorted(paths, key=lambda path: path.stat().st_mtime, reverse=True)


def _comment_row_matches_platform_post(row: dict, platform: str, post_id: str) -> bool:
    if platform == "zhihu":
        return str(row.get("content_id") or "") == post_id
    return str(row.get("note_id") or "") == post_id


def _read_platform_comments_jsonl(
    platform: str,
    post_id: str,
    limit: int,
    *,
    since_line_by_path: dict[Path, int] | None = None,
) -> list[dict]:
    """Read comments for a post from MediaCrawler comment jsonl files."""
    comments: list[dict] = []
    for path in _comment_jsonl_paths(platform):
        start_line = since_line_by_path.get(path, 0) if since_line_by_path else 0
        found_in_file: list[dict] = []
        with path.open(encoding="utf-8") as handle:
            for line_number, line in enumerate(handle):
                if line_number < start_line:
                    continue
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if _comment_row_matches_platform_post(row, platform, post_id):
                    found_in_file.append(row)
        if found_in_file:
            comments.extend(found_in_file)
            break
    return comments[:limit]


def _zhihu_comment_lookup_id(post_id: str) -> str:
    """Return the Zhihu content_id used in comment rows."""
    if not post_id.startswith(("http://", "https://")):
        return post_id
    clean_url = post_id.split("?")[0].rstrip("/")
    parts = clean_url.split("/")
    if "/question/" in clean_url and "/answer/" in clean_url:
        return parts[-1]
    if "zhuanlan.zhihu.com/p/" in clean_url:
        return parts[-1]
    if "/zvideo/" in clean_url:
        return parts[-1]
    return post_id


def _lookup_zhihu_content_url(post_id: str) -> str | None:
    """Resolve a Zhihu content_id to the full URL required by MediaCrawler detail mode."""
    if post_id.startswith(("http://", "https://")):
        return post_id

    jsonl_dir = _MC_PATH / "data" / "zhihu" / "jsonl"
    if not jsonl_dir.is_dir():
        return None

    files = sorted(jsonl_dir.glob("search_contents_*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if str(row.get("content_id") or "") == post_id:
                    url = row.get("content_url") or row.get("url")
                    return str(url) if url else None
    return None


def _configure_xhs(keywords: list[str] | str, limit_per_keyword: int, **kwargs: Any) -> None:
    """Set MediaCrawler config globals for an XHS keyword search."""
    import config as mc_config

    _cleanup_orphaned_cdp_browsers("xhs")

    keyword_list = _cap_keywords(_normalize_keywords(keywords))
    if not keyword_list:
        raise ValueError("At least one keyword is required for XHS search")

    _apply_platform_login_config(mc_config, "xhs")
    mc_config.PLATFORM = "xhs"
    mc_config.CRAWLER_TYPE = "search"
    mc_config.KEYWORDS = ",".join(keyword_list)
    mc_config.CRAWLER_MAX_NOTES_COUNT = _cap_limit_per_keyword(limit_per_keyword)
    fetch_comments = _comments_during_search_enabled()
    mc_config.ENABLE_GET_COMMENTS = fetch_comments
    if fetch_comments:
        mc_config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES = _max_comments_per_note()
        _disable_comment_relevance_gate()
    mc_config.SAVE_DATA_OPTION = "jsonl"
    mc_config.ENABLE_CDP_MODE = True
    mc_config.CDP_CONNECT_EXISTING = False
    mc_config.BROWSER_LAUNCH_TIMEOUT = _browser_launch_timeout()
    _apply_cdp_headless(mc_config)
    mc_config.SAVE_LOGIN_STATE = True

    sort = kwargs.get("sort")
    if sort == "latest":
        mc_config.SORT_TYPE = "time_descending"
    elif sort == "hot":
        mc_config.SORT_TYPE = "popularity_descending"
    else:
        mc_config.SORT_TYPE = ""


def _disable_comment_relevance_gate() -> None:
    """Keep post search filtering; do not drop comments via passes_comment during crawl."""
    import config as mc_config

    mc_config.ENABLE_RELEVANCE_GATE = False


async def _run_xhs_crawler(phase: str = "xhs crawl") -> None:
    """Run MediaCrawler XHS; writes results to data/xhs/jsonl/."""
    async with _BrowserLease("xhs"):
        await _run_xhs_crawler_unlocked(phase)


async def _run_xhs_crawler_unlocked(phase: str = "xhs crawl") -> None:
    _begin_mediacrawler_run_log("xhs", phase)
    original_cwd = os.getcwd()
    os.chdir(_MC_PATH)
    try:
        import main as mc_main
        from main import CrawlerFactory, async_cleanup

        _install_mediacrawler_payload_filter()
        crawler = CrawlerFactory.create_crawler(platform="xhs")
        mc_main.crawler = crawler
        await crawler.start()
        await async_cleanup()
    finally:
        _end_mediacrawler_run_log()
        os.chdir(original_cwd)


def _read_xhs_jsonl(
    keywords: list[str] | str,
    limit_per_keyword: int,
    since_line: int | None = None,
) -> list[dict]:
    """Load posts for one or more keywords from the latest search_contents jsonl file."""
    keyword_list = _normalize_keywords(keywords)
    if not keyword_list:
        return []

    jsonl_dir = _MC_PATH / "data" / "xhs" / "jsonl"
    if not jsonl_dir.is_dir():
        return []

    today_file = _search_contents_jsonl_path("xhs")
    if not today_file.exists():
        if since_line is not None:
            return []
        candidates = sorted(
            jsonl_dir.glob("search_contents_*.jsonl"),
            key=lambda path: path.stat().st_mtime,
        )
        if not candidates:
            return []
        today_file = candidates[-1]

    keyword_set = set(keyword_list)
    by_keyword: dict[str, list[dict]] = {keyword: [] for keyword in keyword_list}
    with today_file.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle):
            if since_line is not None and line_number < since_line:
                continue
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            source_keyword = row.get("source_keyword")
            if source_keyword in keyword_set:
                by_keyword[source_keyword].append(row)

    posts: list[dict] = []
    for keyword in keyword_list:
        posts.extend(by_keyword[keyword][-limit_per_keyword:])
    return posts


def _lookup_post_by_id(post_id: str) -> list[dict]:
    """Scan search_contents jsonl files for a row matching note_id (used after detail crawl)."""
    jsonl_dir = _MC_PATH / "data" / "xhs" / "jsonl"
    if not jsonl_dir.is_dir():
        return []
    files = sorted(jsonl_dir.glob("search_contents_*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    if row.get("note_id") == post_id:
                        return [row]
                except json.JSONDecodeError:
                    continue
    return []


def _sanitize_comment(raw: dict, platform: str, parent_post_id: str) -> dict:
    """Normalize and hash a raw MediaCrawler comment dict."""
    if platform == "zhihu":
        return {
            "platform": platform,
            "comment_id": raw.get("comment_id") or raw.get("id", ""),
            "parent_post_id": raw.get("content_id") or parent_post_id,
            "parent_comment_id": raw.get("parent_comment_id"),
            "content": raw.get("content") or raw.get("text", ""),
            "author_pseudonym": raw.get("user_nickname") or raw.get("nickname") or "匿名",
            "upvotes": _first_present(raw.get("like_count"), raw.get("upvote_count")),
            "created_at": raw.get("publish_time") or raw.get("created_at"),
        }
    if platform == "tieba":
        return {
            "platform": platform,
            "comment_id": raw.get("comment_id") or raw.get("id", ""),
            "parent_post_id": raw.get("note_id") or parent_post_id,
            "parent_comment_id": raw.get("parent_comment_id"),
            "content": raw.get("content") or raw.get("text", ""),
            "author_pseudonym": raw.get("user_nickname") or raw.get("nickname") or "匿名",
            "upvotes": _first_present(raw.get("like_count"), raw.get("upvote_count")),
            "created_at": raw.get("publish_time") or raw.get("created_at"),
        }
    if platform == "weibo":
        return {
            "platform": platform,
            "comment_id": raw.get("comment_id") or raw.get("id", ""),
            "parent_post_id": raw.get("note_id") or parent_post_id,
            "parent_comment_id": raw.get("parent_comment_id"),
            "content": raw.get("content") or raw.get("text", ""),
            "author_pseudonym": raw.get("nickname") or raw.get("author_name") or "匿名",
            "upvotes": _first_present(
                raw.get("comment_like_count"),
                raw.get("like_count"),
                raw.get("upvote_count"),
            ),
            "created_at": raw.get("create_date_time") or raw.get("created_at"),
        }
    return {
        "platform": platform,
        "comment_id": raw.get("comment_id") or raw.get("id", ""),
        "parent_post_id": parent_post_id,
        "parent_comment_id": raw.get("parent_comment_id"),
        "content": raw.get("content") or raw.get("text", ""),
        "author_pseudonym": raw.get("nickname") or raw.get("author_name", "匿名"),
        "upvotes": _first_present(
            raw.get("like_count"),
            raw.get("upvote_count"),
        ),  # like_count is the actual like counter
        "created_at": None,
    }


def _lookup_xsec_token(post_id: str) -> str | None:
    """Scan stored search_contents jsonl files (newest first) for this post's xsec_token."""
    jsonl_dir = _MC_PATH / "data" / "xhs" / "jsonl"
    if not jsonl_dir.is_dir():
        return None
    files = sorted(jsonl_dir.glob("search_contents_*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    if row.get("note_id") == post_id:
                        return row.get("xsec_token") or ""
                except json.JSONDecodeError:
                    continue
    return None


def _xhs_comment_jsonl_paths(jsonl_dir: Path) -> list[Path]:
    """search + detail crawls write different comment file prefixes."""
    paths = list(jsonl_dir.glob("search_comments_*.jsonl")) + list(
        jsonl_dir.glob("detail_comments_*.jsonl")
    )
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)


def _reset_xhs_comment_relevance_context() -> None:
    """Detail comment fetches must not inherit a stale search keyword filter."""
    _disable_comment_relevance_gate()
    try:
        from var import source_keyword_var

        source_keyword_var.set("")
    except ImportError:
        pass


def _read_xhs_comments_jsonl(post_id: str, limit: int) -> list[dict]:
    """Load comments from search_comments or detail_comments jsonl (newest files first)."""
    jsonl_dir = _MC_PATH / "data" / "xhs" / "jsonl"
    if not jsonl_dir.is_dir():
        return []

    files = _xhs_comment_jsonl_paths(jsonl_dir)

    comments: list[dict] = []
    for path in files:
        found_in_file: list[dict] = []
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    if row.get("note_id") == post_id:
                        found_in_file.append(row)
                except json.JSONDecodeError:
                    continue
        if found_in_file:
            comments.extend(found_in_file)
            break

    return comments[:limit]


def _configure_xhs_detail_batch(
    note_specs: list[tuple[str, str]],
    max_comments: int,
) -> None:
    """Configure one detail crawl for multiple notes (single browser session)."""
    import config as mc_config

    note_urls = [
        f"https://www.xiaohongshu.com/explore/{post_id}"
        f"?xsec_token={xsec_token}&xsec_source=pc_search"
        for post_id, xsec_token in note_specs
        if post_id and xsec_token
    ]
    if not note_urls:
        raise ValueError("No valid note URLs for detail comment fetch")

    mc_config.PLATFORM = "xhs"
    _apply_platform_login_config(mc_config, "xhs")
    mc_config.CRAWLER_TYPE = "detail"
    mc_config.SAVE_DATA_OPTION = "jsonl"
    mc_config.ENABLE_GET_COMMENTS = True
    mc_config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES = max_comments
    mc_config.ENABLE_CDP_MODE = True
    mc_config.CDP_CONNECT_EXISTING = False
    mc_config.BROWSER_LAUNCH_TIMEOUT = _browser_launch_timeout()
    mc_config.SAVE_LOGIN_STATE = True
    _apply_cdp_headless(mc_config)
    mc_config.XHS_SPECIFIED_NOTE_URL_LIST = note_urls
    _reset_xhs_comment_relevance_context()


def _configure_xhs_detail(post_id: str, xsec_token: str, max_comments: int = 50) -> None:
    """Configure MediaCrawler globals for fetching a specific note (detail + comments mode)."""
    _configure_xhs_detail_batch([(post_id, xsec_token)], max_comments)


def _configure_zhihu(keywords: list[str] | str, limit_per_keyword: int) -> None:
    """Set MediaCrawler config globals for a Zhihu keyword search."""
    import config as mc_config

    keyword_list = _cap_keywords(_normalize_keywords(keywords))
    if not keyword_list:
        raise ValueError("At least one keyword is required for Zhihu search")

    _apply_platform_login_config(mc_config, "zhihu")

    mc_config.PLATFORM = "zhihu"
    mc_config.CRAWLER_TYPE = "search"
    mc_config.KEYWORDS = ",".join(keyword_list)
    mc_config.CRAWLER_MAX_NOTES_COUNT = _cap_limit_per_keyword(limit_per_keyword)
    mc_config.ENABLE_GET_COMMENTS = False  # comments are a separate step for Zhihu
    # Pitfall relevance gate drops most Zhihu search snippets (title rarely has 避雷).
    mc_config.ENABLE_RELEVANCE_GATE = False
    mc_config.SAVE_DATA_OPTION = "jsonl"
    mc_config.ENABLE_CDP_MODE = True
    mc_config.CDP_CONNECT_EXISTING = False
    mc_config.BROWSER_LAUNCH_TIMEOUT = _browser_launch_timeout()
    mc_config.SAVE_LOGIN_STATE = True
    _apply_cdp_headless(mc_config)


def _configure_zhihu_detail(urls: list[str], max_comments: int) -> None:
    """Set MediaCrawler config globals for Zhihu detail comments."""
    import config as mc_config

    mc_config.PLATFORM = "zhihu"
    _apply_platform_login_config(mc_config, "zhihu")
    mc_config.CRAWLER_TYPE = "detail"
    mc_config.ZHIHU_SPECIFIED_ID_LIST = urls
    mc_config.ENABLE_GET_COMMENTS = True
    mc_config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES = max_comments
    mc_config.ENABLE_RELEVANCE_GATE = False
    mc_config.SAVE_DATA_OPTION = "jsonl"
    mc_config.ENABLE_CDP_MODE = True
    mc_config.CDP_CONNECT_EXISTING = False
    mc_config.BROWSER_LAUNCH_TIMEOUT = _browser_launch_timeout()
    mc_config.SAVE_LOGIN_STATE = True
    _apply_cdp_headless(mc_config)


async def _run_zhihu_crawler(phase: str = "zhihu crawl") -> None:
    """Run MediaCrawler Zhihu; writes results to data/zhihu/jsonl/."""
    async with _BrowserLease("zhihu"):
        await _run_zhihu_crawler_unlocked(phase)


async def _run_zhihu_crawler_unlocked(phase: str = "zhihu crawl") -> None:
    _begin_mediacrawler_run_log("zhihu", phase)
    original_cwd = os.getcwd()
    os.chdir(_MC_PATH)
    try:
        import main as mc_main
        from main import CrawlerFactory, async_cleanup

        _install_mediacrawler_payload_filter()
        crawler = CrawlerFactory.create_crawler(platform="zhihu")
        mc_main.crawler = crawler
        await crawler.start()
        await async_cleanup()
    finally:
        _end_mediacrawler_run_log()
        os.chdir(original_cwd)


def _read_zhihu_jsonl(
    keywords: list[str] | str,
    limit_per_keyword: int,
    since_line: int | None = None,
) -> list[dict]:
    """Load posts for one or more keywords from the latest Zhihu search_contents jsonl."""
    keyword_list = _normalize_keywords(keywords)
    if not keyword_list:
        return []

    jsonl_dir = _MC_PATH / "data" / "zhihu" / "jsonl"
    if not jsonl_dir.is_dir():
        return []

    today_file = _search_contents_jsonl_path("zhihu")
    if not today_file.exists():
        if since_line is not None:
            return []
        candidates = sorted(
            jsonl_dir.glob("search_contents_*.jsonl"),
            key=lambda p: p.stat().st_mtime,
        )
        if not candidates:
            return []
        today_file = candidates[-1]

    keyword_set = set(keyword_list)
    by_keyword: dict[str, list[dict]] = {kw: [] for kw in keyword_list}
    with today_file.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle):
            if since_line is not None and line_number < since_line:
                continue
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
                src_kw = row.get("source_keyword", "")
                if src_kw in keyword_set:
                    by_keyword[src_kw].append(row)
            except json.JSONDecodeError:
                continue

    posts: list[dict] = []
    for kw in keyword_list:
        posts.extend(by_keyword[kw][-limit_per_keyword:])
    return posts


def _configure_tieba(keywords: list[str] | str, limit_per_keyword: int) -> None:
    """Set MediaCrawler config globals for a Tieba keyword search."""
    import config as mc_config

    keyword_list = _cap_keywords(_normalize_keywords(keywords))
    if not keyword_list:
        raise ValueError("At least one keyword is required for Tieba search")

    _apply_platform_login_config(mc_config, "tieba")

    mc_config.PLATFORM = "tieba"
    mc_config.CRAWLER_TYPE = "search"
    mc_config.KEYWORDS = ",".join(keyword_list)
    mc_config.CRAWLER_MAX_NOTES_COUNT = _cap_limit_per_keyword(limit_per_keyword)
    mc_config.ENABLE_GET_COMMENTS = False
    mc_config.SAVE_DATA_OPTION = "jsonl"
    mc_config.ENABLE_CDP_MODE = True
    mc_config.CDP_CONNECT_EXISTING = False
    mc_config.BROWSER_LAUNCH_TIMEOUT = _browser_launch_timeout()
    mc_config.SAVE_LOGIN_STATE = True
    _apply_cdp_headless(mc_config)


def _configure_tieba_detail(post_ids: list[str], max_comments: int) -> None:
    """Set MediaCrawler config globals for Tieba detail comments."""
    import config as mc_config

    mc_config.PLATFORM = "tieba"
    _apply_platform_login_config(mc_config, "tieba")
    mc_config.CRAWLER_TYPE = "detail"
    mc_config.TIEBA_SPECIFIED_ID_LIST = post_ids
    mc_config.ENABLE_GET_COMMENTS = True
    mc_config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES = max_comments
    mc_config.SAVE_DATA_OPTION = "jsonl"
    mc_config.ENABLE_CDP_MODE = True
    mc_config.CDP_CONNECT_EXISTING = False
    mc_config.BROWSER_LAUNCH_TIMEOUT = _browser_launch_timeout()
    mc_config.SAVE_LOGIN_STATE = True
    _apply_cdp_headless(mc_config)


def _configure_weibo(keywords: list[str] | str, limit_per_keyword: int, **kwargs: Any) -> None:
    """Set MediaCrawler config globals for a Weibo keyword search."""
    import config as mc_config

    keyword_list = _cap_keywords(_normalize_keywords(keywords))
    if not keyword_list:
        raise ValueError("At least one keyword is required for Weibo search")

    _apply_platform_login_config(mc_config, "weibo")

    # MediaCrawler uses "wb" internally, but the MCP/API surface uses "weibo".
    mc_config.PLATFORM = "wb"
    mc_config.CRAWLER_TYPE = "search"
    mc_config.KEYWORDS = ",".join(keyword_list)
    mc_config.CRAWLER_MAX_NOTES_COUNT = _cap_limit_per_keyword(limit_per_keyword)
    mc_config.ENABLE_GET_COMMENTS = False
    mc_config.SAVE_DATA_OPTION = "jsonl"
    mc_config.ENABLE_CDP_MODE = True
    mc_config.CDP_CONNECT_EXISTING = False
    mc_config.BROWSER_LAUNCH_TIMEOUT = _browser_launch_timeout()
    mc_config.SAVE_LOGIN_STATE = True
    mc_config.WEIBO_SEARCH_TYPE = kwargs.get("search_type") or "default"
    mc_config.ENABLE_WEIBO_FULL_TEXT = True
    _apply_cdp_headless(mc_config)


def _configure_weibo_detail(post_ids: list[str], max_comments: int) -> None:
    """Set MediaCrawler config globals for Weibo detail comments."""
    import config as mc_config

    # MediaCrawler uses "wb" internally, but the MCP/API surface uses "weibo".
    mc_config.PLATFORM = "wb"
    _apply_platform_login_config(mc_config, "weibo")
    mc_config.CRAWLER_TYPE = "detail"
    mc_config.WEIBO_SPECIFIED_ID_LIST = post_ids
    mc_config.ENABLE_GET_COMMENTS = True
    mc_config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES = max_comments
    mc_config.SAVE_DATA_OPTION = "jsonl"
    mc_config.ENABLE_CDP_MODE = True
    mc_config.CDP_CONNECT_EXISTING = False
    mc_config.BROWSER_LAUNCH_TIMEOUT = _browser_launch_timeout()
    mc_config.SAVE_LOGIN_STATE = True
    mc_config.WEIBO_SEARCH_TYPE = "default"
    mc_config.ENABLE_WEIBO_FULL_TEXT = True
    _apply_cdp_headless(mc_config)


async def _run_tieba_crawler(phase: str = "tieba crawl") -> None:
    """Run MediaCrawler Tieba; writes results to data/tieba/jsonl/."""
    async with _BrowserLease("tieba"):
        await _run_tieba_crawler_unlocked(phase)


async def _run_tieba_crawler_unlocked(phase: str = "tieba crawl") -> None:
    _begin_mediacrawler_run_log("tieba", phase)
    original_cwd = os.getcwd()
    os.chdir(_MC_PATH)
    try:
        import main as mc_main
        from main import CrawlerFactory, async_cleanup

        _install_mediacrawler_payload_filter()
        crawler = CrawlerFactory.create_crawler(platform="tieba")
        mc_main.crawler = crawler
        await crawler.start()
        await async_cleanup()
    finally:
        _end_mediacrawler_run_log()
        os.chdir(original_cwd)


async def _run_weibo_crawler(phase: str = "weibo crawl") -> None:
    """Run MediaCrawler Weibo; writes results to data/weibo/jsonl/."""
    async with _BrowserLease("weibo"):
        await _run_weibo_crawler_unlocked(phase)


async def _run_weibo_crawler_unlocked(phase: str = "weibo crawl") -> None:
    _begin_mediacrawler_run_log("weibo", phase)
    original_cwd = os.getcwd()
    os.chdir(_MC_PATH)
    try:
        import main as mc_main
        from main import CrawlerFactory, async_cleanup

        _install_mediacrawler_payload_filter()
        crawler = CrawlerFactory.create_crawler(platform="wb")
        mc_main.crawler = crawler
        await crawler.start()
        await async_cleanup()
    finally:
        _end_mediacrawler_run_log()
        os.chdir(original_cwd)


def _read_tieba_jsonl(
    keywords: list[str] | str,
    limit_per_keyword: int,
    since_line: int | None = None,
) -> list[dict]:
    """Load posts for one or more keywords from the latest Tieba search_contents jsonl."""
    keyword_list = _normalize_keywords(keywords)
    if not keyword_list:
        return []

    jsonl_dir = _MC_PATH / "data" / "tieba" / "jsonl"
    if not jsonl_dir.is_dir():
        return []

    today_file = _search_contents_jsonl_path("tieba")
    if not today_file.exists():
        if since_line is not None:
            return []
        candidates = sorted(
            jsonl_dir.glob("search_contents_*.jsonl"),
            key=lambda p: p.stat().st_mtime,
        )
        if not candidates:
            return []
        today_file = candidates[-1]

    keyword_set = set(keyword_list)
    by_keyword: dict[str, list[dict]] = {kw: [] for kw in keyword_list}
    with today_file.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle):
            if since_line is not None and line_number < since_line:
                continue
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
                src_kw = row.get("source_keyword", "")
                if src_kw in keyword_set:
                    by_keyword[src_kw].append(row)
            except json.JSONDecodeError:
                continue

    posts: list[dict] = []
    for kw in keyword_list:
        posts.extend(by_keyword[kw][-limit_per_keyword:])
    return posts


def _read_weibo_jsonl(
    keywords: list[str] | str,
    limit_per_keyword: int,
    since_line: int | None = None,
) -> list[dict]:
    """Load posts for one or more keywords from the latest Weibo search_contents jsonl."""
    keyword_list = _normalize_keywords(keywords)
    if not keyword_list:
        return []

    jsonl_dir = _MC_PATH / "data" / "weibo" / "jsonl"
    if not jsonl_dir.is_dir():
        return []

    today_file = _search_contents_jsonl_path("weibo")
    if not today_file.exists():
        if since_line is not None:
            return []
        candidates = sorted(
            jsonl_dir.glob("search_contents_*.jsonl"),
            key=lambda p: p.stat().st_mtime,
        )
        if not candidates:
            return []
        today_file = candidates[-1]

    keyword_set = set(keyword_list)
    by_keyword: dict[str, list[dict]] = {kw: [] for kw in keyword_list}
    with today_file.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle):
            if since_line is not None and line_number < since_line:
                continue
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
                src_kw = row.get("source_keyword", "")
                if src_kw in keyword_set:
                    by_keyword[src_kw].append(row)
            except json.JSONDecodeError:
                continue

    posts: list[dict] = []
    for kw in keyword_list:
        posts.extend(by_keyword[kw][-limit_per_keyword:])
    return posts


async def _ensure_xhs_comments_cached(post_ids: list[str], limit_per_post: int) -> list[str]:
    """Fetch comments for posts missing from jsonl in one detail browser session."""
    missing = [pid for pid in post_ids if pid and not _read_xhs_comments_jsonl(pid, 1)]
    if not missing:
        return []

    note_specs: list[tuple[str, str]] = []
    for post_id in missing:
        token = _lookup_xsec_token(post_id)
        if token:
            note_specs.append((post_id, token))

    if not note_specs:
        logger.warning("mediacrawler_xhs_comments_prefetch_skipped", reason="no_xsec_tokens", post_ids=missing)
        return missing

    logger.info(
        "mediacrawler_xhs_comments_prefetch",
        post_ids=[pid for pid, _ in note_specs],
        count=len(note_specs),
    )
    async with _BrowserLease("xhs"):
        _configure_xhs_detail_batch(note_specs, max_comments=limit_per_post)
        phase = f"comments for {len(note_specs)} note(s)"
        await _run_xhs_crawler_unlocked(phase)
        still_missing = [pid for pid in missing if not _read_xhs_comments_jsonl(pid, 1)]
    return still_missing


async def _ensure_platform_comments_cached(platform: str, post_id: str, limit: int) -> list[dict]:
    """Fetch non-XHS platform comments via MediaCrawler detail mode when cache is empty."""
    lookup_post_id = _zhihu_comment_lookup_id(post_id) if platform == "zhihu" else post_id
    cached = _read_platform_comments_jsonl(platform, lookup_post_id, limit)
    if cached:
        logger.info(
            "mediacrawler_platform_comments_from_cache",
            platform=platform,
            post_id=lookup_post_id,
            count=len(cached),
        )
        return cached

    detail_path = _comments_jsonl_path(platform, "detail")
    known_paths = list(dict.fromkeys([*_comment_jsonl_paths(platform), detail_path]))
    before_counts = _line_counts_for_paths(known_paths)

    logger.info("mediacrawler_platform_comments_prefetch_single", platform=platform, post_id=post_id, limit=limit)
    async with _BrowserLease(platform):
        if platform == "zhihu":
            url = _lookup_zhihu_content_url(post_id)
            if not url:
                logger.warning("mediacrawler_zhihu_comment_url_missing", post_id=post_id)
                return []
            _configure_zhihu_detail([url], max_comments=limit)
            await _run_zhihu_crawler_unlocked(phase=f"zhihu comments {lookup_post_id}")
        elif platform == "tieba":
            _configure_tieba_detail([post_id], max_comments=limit)
            await _run_tieba_crawler_unlocked(phase=f"tieba comments {post_id}")
        elif platform == "weibo":
            _configure_weibo_detail([post_id], max_comments=limit)
            await _run_weibo_crawler_unlocked(phase=f"weibo comments {post_id}")
        else:
            return []

    comments = _read_platform_comments_jsonl(platform, lookup_post_id, limit, since_line_by_path=before_counts)
    if not comments:
        comments = _read_platform_comments_jsonl(platform, lookup_post_id, limit)
    logger.info(
        "mediacrawler_platform_comments_done",
        platform=platform,
        post_id=lookup_post_id,
        count=len(comments),
    )
    return comments


async def _ensure_platform_comments_cached_batch(
    platform: str, post_ids: list[str], limit: int
) -> list[dict]:
    """Fetch comments for multiple non-XHS posts in a single browser session.

    This is the batch counterpart of _ensure_platform_comments_cached.  Instead
    of launching Chrome once per post, it collects all uncached IDs, passes the
    full list to _configure_*_detail, and runs the crawler exactly once.

    Return value: flattened list of all comment rows across all posts (cached +
    freshly crawled).  Individual per-post limits are applied at read-back time.
    """
    if platform not in {"zhihu", "tieba", "weibo"}:
        return []

    # Split into already-cached and missing.
    cached: list[dict] = []
    missing: list[str] = []
    for pid in post_ids:
        lookup_id = _zhihu_comment_lookup_id(pid) if platform == "zhihu" else pid
        rows = _read_platform_comments_jsonl(platform, lookup_id, limit)
        if rows:
            cached.extend(rows)
        else:
            missing.append(pid)

    if not missing:
        return cached

    # For Zhihu we need full content URLs; silently drop posts without one.
    if platform == "zhihu":
        urls = [_lookup_zhihu_content_url(pid) for pid in missing]
        id_url_pairs = [(pid, url) for pid, url in zip(missing, urls) if url]
        if not id_url_pairs:
            logger.warning(
                "mediacrawler_zhihu_batch_comment_no_urls",
                post_ids=missing,
            )
            return cached
        crawl_ids = [url for _, url in id_url_pairs]
        lookup_ids = [_zhihu_comment_lookup_id(pid) for pid, _ in id_url_pairs]
    else:
        crawl_ids = missing
        lookup_ids = missing

    detail_path = _comments_jsonl_path(platform, "detail")
    known_paths = list(dict.fromkeys([*_comment_jsonl_paths(platform), detail_path]))
    before_counts = _line_counts_for_paths(known_paths)

    logger.info(
        "mediacrawler_platform_batch_comments_prefetch",
        platform=platform,
        count=len(crawl_ids),
        post_ids=lookup_ids,
    )

    async with _BrowserLease(platform):
        if platform == "zhihu":
            _configure_zhihu_detail(crawl_ids, max_comments=limit)
            await _run_zhihu_crawler_unlocked(phase=f"zhihu batch comments {len(crawl_ids)} posts")
        elif platform == "tieba":
            _configure_tieba_detail(crawl_ids, max_comments=limit)
            await _run_tieba_crawler_unlocked(phase=f"tieba batch comments {len(crawl_ids)} posts")
        elif platform == "weibo":
            _configure_weibo_detail(crawl_ids, max_comments=limit)
            await _run_weibo_crawler_unlocked(phase=f"weibo batch comments {len(crawl_ids)} posts")

    fresh: list[dict] = []
    for lookup_id in lookup_ids:
        rows = _read_platform_comments_jsonl(
            platform, lookup_id, limit, since_line_by_path=before_counts
        )
        if not rows:
            rows = _read_platform_comments_jsonl(platform, lookup_id, limit)
        fresh.extend(rows)

    logger.info(
        "mediacrawler_platform_batch_comments_done",
        platform=platform,
        cached=len(cached),
        fresh=len(fresh),
    )
    return cached + fresh


_PLATFORM_COOKIE_ENV: dict[str, str] = {
    "xhs": "MEDIACRAWLER_XHS_COOKIE",
    "zhihu": "MEDIACRAWLER_ZHIHU_COOKIE",
    "tieba": "MEDIACRAWLER_TIEBA_COOKIE",
    "weibo": "MEDIACRAWLER_WEIBO_COOKIE",
    "bilibili": "MEDIACRAWLER_BILIBILI_COOKIE",
}
# Platforms with a real code path in _raw_search_batch
_WIRED_PLATFORMS = frozenset({"xhs", "zhihu", "tieba", "weibo"})


def _has_saved_session(platform: str) -> bool:
    """Return True if a Playwright browser_data dir contains a Cookies file."""
    browser_data = _MC_PATH / "browser_data"
    platform_aliases = [platform]
    if platform == "weibo":
        platform_aliases.append("wb")
    candidates = [
        candidate
        for alias in platform_aliases
        for candidate in (
            browser_data / f"cdp_{alias}_user_data_dir" / "Default" / "Cookies",
            browser_data / f"{alias}_user_data_dir" / "Default" / "Cookies",
        )
    ]
    return any(p.exists() and p.stat().st_size > 0 for p in candidates)


def _configure_platform_auth(platform: str, *, qrcode: bool) -> None:
    """Configure MediaCrawler for a no-content auth operation."""
    _cleanup_orphaned_cdp_browsers(platform)

    if platform == "xhs":
        _configure_xhs(["greenflags-auth-check"], 1)
    elif platform == "zhihu":
        _configure_zhihu(["greenflags-auth-check"], 1)
    elif platform == "tieba":
        _configure_tieba(["greenflags-auth-check"], 1)
    elif platform == "weibo":
        _configure_weibo(["greenflags-auth-check"], 1)
    else:
        raise ValueError(f"Unsupported auth platform: {platform}")

    import config as mc_config

    mc_config.CRAWLER_TYPE = "auth_probe"
    mc_config.ENABLE_GET_COMMENTS = False
    if qrcode:
        mc_config.LOGIN_TYPE = "qrcode"
        mc_config.COOKIES = ""
        mc_config.HEADLESS = False
        mc_config.CDP_HEADLESS = False
    elif _read_session_cookie(platform):
        mc_config.LOGIN_TYPE = "qrcode"
        mc_config.COOKIES = ""


def _sync_client_auth_cookie(client: Any, cookie: str) -> None:
    from tools import utils as mc_utils

    cookie = cookie.strip()
    if not cookie:
        return
    client.headers["Cookie"] = cookie
    client.cookie_dict = mc_utils.convert_str_cookie_to_dict(cookie)


async def _prepare_browser_auth_cookie(crawler: Any, platform: str, cookie: str) -> None:
    if not cookie:
        return
    await crawler.browser_context.clear_cookies()
    await _inject_auth_cookie(crawler.browser_context, platform, cookie)
    if platform == "tieba" and hasattr(crawler, "_navigate_to_tieba_via_baidu"):
        await crawler._navigate_to_tieba_via_baidu()
    else:
        await _safe_auth_reload(crawler, platform)


async def _apply_client_session_cookie(
    crawler: Any,
    platform: str,
    client: Any,
    cookie: str,
) -> None:
    if not cookie:
        return
    _sync_client_auth_cookie(client, cookie)
    await client.update_cookies(
        browser_context=crawler.browser_context,
        urls=getattr(crawler, "cookie_urls", None),
    )


async def _probe_platform_pong(crawler: Any, platform: str, client: Any) -> bool:
    if platform == "tieba":
        return bool(await client.pong(browser_context=crawler.browser_context))
    return bool(await client.pong())


async def _create_platform_auth_client(crawler: Any, platform: str) -> Any:
    if platform == "xhs":
        return await crawler.create_xhs_client(None)
    if platform == "zhihu":
        return await crawler.create_zhihu_client(None)
    if platform == "weibo":
        await asyncio.sleep(2)
        return await crawler.create_weibo_client(None)
    if platform == "tieba":
        return await crawler.create_tieba_client(None, None)
    raise ValueError(f"Unsupported auth platform: {platform}")


async def _retry_platform_auth_probe(
    crawler: Any,
    platform: str,
    client: Any,
    cookie: str,
) -> bool:
    if not cookie:
        return False
    await _prepare_browser_auth_cookie(crawler, platform, cookie)
    await _apply_client_session_cookie(crawler, platform, client, cookie)
    return await _probe_platform_pong(crawler, platform, client)


async def _inject_auth_cookie(browser_context: Any, platform: str, cookie: str) -> None:
    if not cookie:
        return

    from tools import utils as mc_utils

    cookie_dict = mc_utils.convert_str_cookie_to_dict(cookie)
    for domain in _AUTH_COOKIE_DOMAINS[platform]:
        await browser_context.add_cookies(
            [
                {"name": name, "value": value, "domain": domain, "path": "/"}
                for name, value in cookie_dict.items()
                if name and value
            ]
        )


async def _tieba_dom_login_state(page: Any) -> bool | None:
    """Use Tieba's rendered user bar to validate cookies beyond mere presence."""
    state = await page.evaluate(
        """() => ({
            hasLoginButton: Boolean(document.querySelector('li.u_login, a.ju_btn_login')),
            hasUserMenu: Boolean(document.querySelector(
                'a.u_username, a[href*="/home/main?un="], li.u_menu_item'
            )),
        })"""
    )
    if state.get("hasUserMenu"):
        return True
    if state.get("hasLoginButton"):
        return False
    return None


_RECOVERABLE_AUTH_RELOAD_ERRORS = (
    "net::ERR_ABORTED",
    "frame was detached",
    "Target closed",
    "has been closed",
)


def _is_recoverable_auth_reload_error(exc: Exception) -> bool:
    message = str(exc)
    return any(fragment in message for fragment in _RECOVERABLE_AUTH_RELOAD_ERRORS)


_PLATFORM_CLIENT_ATTRS: dict[str, str] = {
    "xhs": "xhs_client",
    "zhihu": "zhihu_client",
    "tieba": "tieba_client",
    "weibo": "wb_client",
}


def _read_crawler_cookie_header(crawler: Any, platform: str) -> str:
    client_attr = _PLATFORM_CLIENT_ATTRS.get(platform)
    if not client_attr:
        return ""
    client = getattr(crawler, client_attr, None)
    if client is None:
        return ""
    headers = getattr(client, "headers", None) or {}
    return str(headers.get("Cookie", "")).strip()


async def _export_browser_auth_cookie(crawler: Any, platform: str) -> SessionExport:
    """Durably export cookies after QR login, retaining rollback state.

    crawler.start() tears down Playwright before returning, so prefer the API
    client's validated Cookie header over a live browser_context export.
    """
    from tools import utils as mc_utils

    cookie_str = _read_crawler_cookie_header(crawler, platform)

    if not cookie_str:
        browser_context = getattr(crawler, "browser_context", None)
        if browser_context is not None:
            try:
                urls = getattr(crawler, "cookie_urls", None)
                cookie_str, _ = await mc_utils.convert_browser_context_cookies(
                    browser_context,
                    urls=urls,
                )
            except Exception as exc:
                logger.debug(
                    "mediacrawler_session_browser_export_failed",
                    platform=platform,
                    error=str(exc),
                )

    if not cookie_str:
        raise SessionExportError("empty_session_cookie", "QR login did not produce a session cookie")
    return export_session_cookie(_REPO_ROOT, platform, cookie_str)


async def _safe_auth_reload(crawler: Any, platform: str) -> None:
    """Reload after cookie injection without turning transient page churn into auth failure."""
    page = getattr(crawler, "context_page", None)
    if page is None:
        return

    try:
        await page.reload(wait_until="domcontentloaded")
        return
    except Exception as exc:
        if not _is_recoverable_auth_reload_error(exc):
            raise
        logger.debug("mediacrawler_auth_reload_recovered", platform=platform, error=str(exc))

    try:
        page = getattr(crawler, "context_page", None)
        page_closed = page is None or (hasattr(page, "is_closed") and page.is_closed())
        if page_closed:
            crawler.context_page = await crawler.browser_context.new_page()
            page = crawler.context_page

        index_url = getattr(crawler, "index_url", None)
        if page is not None and index_url:
            await page.goto(index_url, wait_until="domcontentloaded", timeout=15_000)
    except Exception as exc:
        logger.debug("mediacrawler_auth_reload_recovery_navigation_failed", platform=platform, error=str(exc))


async def _probe_platform_session_unlocked(platform: str) -> bool:
    """Launch the saved profile and call the platform's real login-state probe."""
    from playwright.async_api import async_playwright

    _configure_platform_auth(platform, qrcode=False)
    import config as mc_config

    platform_key = "wb" if platform == "weibo" else platform
    crawler = None
    cookie = _effective_auth_cookie(platform)
    original_cwd = os.getcwd()
    try:
        os.chdir(_MC_PATH)
        from main import CrawlerFactory

        crawler = CrawlerFactory.create_crawler(platform=platform_key)
        async with async_playwright() as playwright:
            user_agent = getattr(crawler, "mobile_user_agent", None) or crawler.user_agent
            if mc_config.ENABLE_CDP_MODE:
                crawler.browser_context = await crawler.launch_browser_with_cdp(
                    playwright,
                    None,
                    user_agent,
                    headless=mc_config.CDP_HEADLESS,
                )
            else:
                crawler.browser_context = await crawler.launch_browser(
                    playwright.chromium,
                    None,
                    user_agent,
                    headless=mc_config.HEADLESS,
                )

            if platform == "tieba":
                await crawler._inject_anti_detection_scripts()
                crawler.context_page = await crawler.browser_context.new_page()
                await crawler._navigate_to_tieba_via_baidu()
            else:
                crawler.context_page = await crawler.browser_context.new_page()
                await crawler.context_page.goto(crawler.index_url, wait_until="domcontentloaded")

            if cookie:
                await _prepare_browser_auth_cookie(crawler, platform, cookie)

            client = await _create_platform_auth_client(crawler, platform)
            await _apply_client_session_cookie(crawler, platform, client, cookie)
            authenticated = await _probe_platform_pong(crawler, platform, client)
            if not authenticated and cookie:
                authenticated = await _retry_platform_auth_probe(crawler, platform, client, cookie)

            if platform == "tieba":
                dom_ok = await _tieba_dom_login_state(crawler.context_page)
                return bool(authenticated and dom_ok is not False)
            return authenticated
    finally:
        try:
            if crawler is not None and getattr(crawler, "browser_context", None):
                await crawler.close()
        except Exception as exc:
            logger.debug("mediacrawler_auth_probe_close_failed", platform=platform, error=str(exc))
        os.chdir(original_cwd)


async def _login_platform_qrcode_unlocked(platform: str) -> SessionExport | None:
    """Run MediaCrawler's visible QR flow without crawling content.

    Returns an uncommitted secure export when crawler.start() yields a cookie.
    The caller must actively validate it, then commit or roll it back.
    """
    _configure_platform_auth(platform, qrcode=True)
    platform_key = "wb" if platform == "weibo" else platform
    crawler = None
    original_cwd = os.getcwd()
    try:
        os.chdir(_MC_PATH)
        from main import CrawlerFactory

        crawler = CrawlerFactory.create_crawler(platform=platform_key)
        await crawler.start()
        return await _export_browser_auth_cookie(crawler, platform)
    finally:
        try:
            if crawler is not None and getattr(crawler, "browser_context", None):
                await crawler.close()
        except Exception as exc:
            logger.debug("mediacrawler_auth_login_close_failed", platform=platform, error=str(exc))
        os.chdir(original_cwd)
    return None


class MediaCrawlerAdapter:
    """Async adapter over MediaCrawler's platform-specific crawlers."""

    async def check_auth(self, platform: str, *, active: bool = True) -> dict[str, Any]:
        """Return a structured authentication status for one platform."""
        if not _MC_PATH.exists():
            return {
                "platform": platform,
                "status": "probe_failed",
                "active": active,
                "credential_source": "none",
                "message": "MediaCrawler is not installed.",
            }
        if platform not in _WIRED_PLATFORMS:
            return {
                "platform": platform,
                "status": "stub",
                "active": active,
                "credential_source": "none",
                "message": "This platform does not have a wired crawler.",
            }

        source = _auth_credential_source(platform)
        if not active:
            return {
                "platform": platform,
                "status": "configured" if source != "none" else "missing",
                "active": False,
                "credential_source": source,
                "message": "Credentials are present but have not been validated." if source != "none" else "No credentials found.",
            }

        try:
            async with _PlatformBrowserLease(platform, browser=True):
                _begin_mediacrawler_run_log(platform, "auth probe")
                try:
                    authenticated = await _probe_platform_session_unlocked(platform)
                finally:
                    _end_mediacrawler_run_log()
        except BrowserBusyError:
            return {
                "platform": platform,
                "status": "busy",
                "active": True,
                "credential_source": source,
                "retryable": True,
                "message": "platform browser busy",
            }
        except Exception as exc:
            logger.warning("mediacrawler_auth_probe_failed", platform=platform, error=str(exc))
            return {
                "platform": platform,
                "status": "probe_failed",
                "active": True,
                "credential_source": source,
                "message": "authentication probe failed",
            }

        return {
            "platform": platform,
            "status": "authenticated" if authenticated else ("expired" if source != "none" else "missing"),
            "active": True,
            "credential_source": source,
            "message": (
                "The platform accepted the current session."
                if authenticated
                else "The platform rejected the configured cookie or saved session."
                if source != "none"
                else "No valid login session is available."
            ),
        }

    async def login_qrcode(self, platform: str) -> dict[str, Any]:
        """Open a visible QR login and actively validate the resulting session."""
        if platform not in _WIRED_PLATFORMS:
            return await self.check_auth(platform, active=False)

        try:
            async with _PlatformBrowserLease(platform, browser=True):
                _begin_mediacrawler_run_log(platform, "qrcode login")
                try:
                    export = await _login_platform_qrcode_unlocked(platform)
                    if export is None:
                        authenticated = False
                    else:
                        try:
                            authenticated = await _probe_platform_session_unlocked(platform)
                        except Exception:
                            authenticated = False
                        if authenticated:
                            export.commit()
                        else:
                            export.rollback()
                finally:
                    _end_mediacrawler_run_log()
        except BrowserBusyError:
            return {
                "platform": platform,
                "status": "busy",
                "active": True,
                "credential_source": _auth_credential_source(platform),
                "retryable": True,
                "message": "platform browser busy",
            }
        except SessionExportError as exc:
            logger.warning(
                "mediacrawler_auth_session_export_failed",
                platform=platform,
                code=exc.code,
            )
            return {
                "platform": platform,
                "status": "probe_failed",
                "active": True,
                "credential_source": _auth_credential_source(platform),
                "retryable": False,
                "code": exc.code,
                "message": "QR session export could not be completed",
            }
        except SystemExit:
            authenticated = False
            logger.warning("mediacrawler_auth_login_aborted", platform=platform)
        except Exception as exc:
            logger.warning("mediacrawler_auth_login_failed", platform=platform, error=str(exc))
            return {
                "platform": platform,
                "status": "probe_failed",
                "active": True,
                "credential_source": _auth_credential_source(platform),
                "message": "QR login could not be validated",
            }

        return {
            "platform": platform,
            "status": "authenticated" if authenticated else "expired",
            "active": True,
            "credential_source": _auth_credential_source(platform),
            "message": "QR login succeeded." if authenticated else "QR login was not completed or could not be validated.",
        }

    def platform_status(self, platform: str) -> str:
        """Return truthful readiness: 'ok', 'unavailable', 'stub', or 'error: ...'."""
        if not _MC_PATH.exists():
            return "unavailable"
        if platform not in _WIRED_PLATFORMS:
            return "stub"
        if _effective_auth_cookie(platform) or _has_saved_session(platform):
            return "ok"
        return "unavailable"

    async def ping(self, platform: str) -> bool:
        return self.platform_status(platform) == "ok"

    async def search(self, platform: str, keyword: str, limit: int = 20, **kwargs: Any) -> list[dict]:
        """Search a platform and return sanitized post dicts."""
        return await self.search_batch(platform, [keyword], limit_per_keyword=limit, **kwargs)

    async def search_batch(
        self,
        platform: str,
        keywords: list[str],
        limit_per_keyword: int = 20,
        **kwargs: Any,
    ) -> list[dict]:
        """Search multiple keywords in one browser session and return sanitized posts."""
        keyword_list = _cap_keywords(_normalize_keywords(keywords))
        if not keyword_list:
            return []
        try:
            async with _PlatformBrowserLease(platform, browser=False):
                raw_posts = await self._raw_search_batch(
                    platform,
                    keyword_list,
                    limit_per_keyword,
                    **kwargs,
                )
                await asyncio.sleep(_RATE_LIMIT_DELAY)
                return [_sanitize_post(p, platform) for p in raw_posts]
        except (AuthRejectedError, BrowserBusyError):
            raise
        except Exception as exc:
            if _looks_like_auth_rejection(exc, platform=platform):
                error = AuthRejectedError(platform, "platform rejected the active session", _auth_evidence(exc))
                error.credential_source = _auth_credential_source(platform)
                raise error from exc
            logger.warning(
                "mediacrawler_search_batch_failed",
                platform=platform,
                keywords=keyword_list,
                error_type=type(exc).__name__,
            )
            raise _typed_adapter_error(platform=platform, phase="search", exc=exc) from exc

    async def get_post_detail(self, platform: str, post_id: str) -> dict | None:
        """Fetch full post content."""
        try:
            async with _PlatformBrowserLease(platform, browser=False):
                raw = await self._raw_post_detail(platform, post_id)
                await asyncio.sleep(_RATE_LIMIT_DELAY)
                return _sanitize_post(raw, platform) if raw else None
        except (AuthRejectedError, BrowserBusyError):
            raise
        except Exception as exc:
            if _looks_like_auth_rejection(exc, platform=platform):
                error = AuthRejectedError(
                    platform,
                    "platform rejected the active session",
                    _auth_evidence(exc),
                    phase="detail",
                )
                error.credential_source = _auth_credential_source(platform)
                raise error from exc
            logger.warning(
                "mediacrawler_post_detail_failed",
                platform=platform,
                post_id=post_id,
                error_type=type(exc).__name__,
            )
            raise _typed_adapter_error(platform=platform, phase="detail", exc=exc) from exc

    async def get_comments(self, platform: str, post_id: str, limit: int = 50) -> list[dict]:
        """Fetch comments for a post."""
        try:
            async with _PlatformBrowserLease(platform, browser=False):
                raw_comments = await self._raw_get_comments(platform, post_id, limit)
                await asyncio.sleep(_RATE_LIMIT_DELAY)
                return [_sanitize_comment(c, platform, post_id) for c in raw_comments]
        except (AuthRejectedError, BrowserBusyError):
            raise
        except Exception as exc:
            if _looks_like_auth_rejection(exc, platform=platform):
                error = AuthRejectedError(
                    platform,
                    "platform rejected the active session",
                    _auth_evidence(exc),
                    phase="comments",
                )
                error.credential_source = _auth_credential_source(platform)
                raise error from exc
            logger.warning(
                "mediacrawler_comments_failed",
                platform=platform,
                post_id=post_id,
                error_type=type(exc).__name__,
            )
            raise _typed_adapter_error(platform=platform, phase="comments", exc=exc) from exc

    async def prefetch_comments(
        self, platform: str, post_ids: list[str], limit: int = 50
    ) -> int:
        """Warm the comment cache for multiple posts in one browser launch.

        For XHS delegates to _ensure_xhs_comments_cached (existing batch path).
        For Zhihu / Tieba / Weibo delegates to _ensure_platform_comments_cached_batch
        (new: single Chrome launch for all posts).

        Returns the number of comment rows that are now available in the cache.
        """
        if not post_ids:
            return 0
        try:
            if platform == "xhs":
                await _ensure_xhs_comments_cached(post_ids, limit)
                return sum(len(_read_xhs_comments_jsonl(pid, limit)) for pid in post_ids)
            if platform in {"zhihu", "tieba", "weibo"}:
                rows = await _ensure_platform_comments_cached_batch(platform, post_ids, limit)
                return len(rows)
            logger.info("prefetch_comments_platform_not_wired", platform=platform)
            return 0
        except (AuthRejectedError, BrowserBusyError):
            raise
        except Exception as exc:
            if _looks_like_auth_rejection(exc, platform=platform):
                error = AuthRejectedError(
                    platform,
                    "platform rejected the active session",
                    _auth_evidence(exc),
                    phase="comments",
                )
                error.credential_source = _auth_credential_source(platform)
                raise error from exc
            logger.warning(
                "prefetch_comments_failed",
                platform=platform,
                error_type=type(exc).__name__,
            )
            raise _typed_adapter_error(platform=platform, phase="comments", exc=exc) from exc

    # ── Internal raw calls ───────────────────────────────────────────────────

    async def _raw_search_batch(
        self,
        platform: str,
        keywords: list[str],
        limit_per_keyword: int,
        **kwargs: Any,
    ) -> list[dict]:
        if not _MC_PATH.exists():
            logger.warning("mediacrawler_path_missing", path=str(_MC_PATH))
            return []

        keyword_list = _cap_keywords(_normalize_keywords(keywords))
        if not keyword_list:
            return []
        limit_per_keyword = _cap_limit_per_keyword(limit_per_keyword)


        if platform == "xhs":
            logger.info("mediacrawler_xhs_search_start", keywords=keyword_list, limit_per_keyword=limit_per_keyword)
            async with _BrowserLease(platform):
                _configure_xhs(keyword_list, limit_per_keyword, **kwargs)
                before_line = _jsonl_line_count(_search_contents_jsonl_path("xhs"))
                await _run_xhs_crawler_unlocked(phase=f"search ({', '.join(keyword_list)})")
                posts = _read_xhs_jsonl(keyword_list, limit_per_keyword, since_line=before_line)
            logger.info("mediacrawler_xhs_search_done", keywords=keyword_list, count=len(posts))
            return posts

        if platform == "zhihu":
            logger.info("mediacrawler_zhihu_search_start", keywords=keyword_list, limit_per_keyword=limit_per_keyword)
            async with _BrowserLease(platform):
                _configure_zhihu(keyword_list, limit_per_keyword)
                before_line = _jsonl_line_count(_search_contents_jsonl_path("zhihu"))
                await _run_zhihu_crawler_unlocked(phase=f"zhihu search ({', '.join(keyword_list)})")
                posts = _read_zhihu_jsonl(keyword_list, limit_per_keyword, since_line=before_line)
            if not posts:
                logger.warning(
                    "mediacrawler_zhihu_search_empty",
                    keywords=keyword_list,
                    **_zhihu_jsonl_diagnostics(keyword_list),
                )
            logger.info("mediacrawler_zhihu_search_done", keywords=keyword_list, count=len(posts))
            return posts

        if platform == "tieba":
            logger.info("mediacrawler_tieba_search_start", keywords=keyword_list, limit_per_keyword=limit_per_keyword)
            async with _BrowserLease(platform):
                _configure_tieba(keyword_list, limit_per_keyword)
                before_line = _jsonl_line_count(_search_contents_jsonl_path("tieba"))
                await _run_tieba_crawler_unlocked(phase=f"tieba search ({', '.join(keyword_list)})")
                posts = _read_tieba_jsonl(keyword_list, limit_per_keyword, since_line=before_line)
            logger.info("mediacrawler_tieba_search_done", keywords=keyword_list, count=len(posts))
            return posts

        if platform == "weibo":
            logger.info("mediacrawler_weibo_search_start", keywords=keyword_list, limit_per_keyword=limit_per_keyword)
            async with _BrowserLease(platform):
                _configure_weibo(keyword_list, limit_per_keyword, **kwargs)
                before_line = _jsonl_line_count(_search_contents_jsonl_path("weibo"))
                await _run_weibo_crawler_unlocked(phase=f"weibo search ({', '.join(keyword_list)})")
                posts = _read_weibo_jsonl(keyword_list, limit_per_keyword, since_line=before_line)
            logger.info("mediacrawler_weibo_search_done", keywords=keyword_list, count=len(posts))
            return posts

        logger.info("platform_not_yet_implemented", platform=platform)
        return []

    async def _raw_post_detail(self, platform: str, post_id: str) -> dict | None:
        if platform != "xhs":
            return None
        if not _MC_PATH.exists():
            logger.warning("mediacrawler_path_missing", path=str(_MC_PATH))
            return None

        xsec_token = _lookup_xsec_token(post_id)
        if not xsec_token:
            logger.warning("mediacrawler_xsec_token_missing", post_id=post_id)
            return None

        logger.info("mediacrawler_xhs_detail_start", post_id=post_id)
        _configure_xhs_detail(post_id, xsec_token, max_comments=0)
        # Disable comments for a pure detail fetch
        import config as mc_config
        mc_config.ENABLE_GET_COMMENTS = False

        await _run_xhs_crawler(phase=f"detail {post_id}")

        # Read the freshly written row from search_contents jsonl
        rows = _read_xhs_jsonl([post_id], limit_per_keyword=1)
        # _read_xhs_jsonl filters by source_keyword; detail mode writes source_keyword=""
        # Fall back to scanning by note_id directly
        if not rows:
            rows = _lookup_post_by_id(post_id)
        result = rows[0] if rows else None
        logger.info("mediacrawler_xhs_detail_done", post_id=post_id, found=result is not None)
        return result

    async def _raw_get_comments(self, platform: str, post_id: str, limit: int) -> list[dict]:
        if not _MC_PATH.exists():
            logger.warning("mediacrawler_path_missing", path=str(_MC_PATH))
            return []

        if platform in {"zhihu", "tieba", "weibo"}:
            return await _ensure_platform_comments_cached(platform, post_id, limit)

        if platform != "xhs":
            return []

        # Fast path: comments may already be in jsonl from the search session (same browser)
        cached = _read_xhs_comments_jsonl(post_id, limit)
        if cached:
            logger.info("mediacrawler_xhs_comments_from_cache", post_id=post_id, count=len(cached))
            return cached

        logger.info("mediacrawler_xhs_comments_prefetch_single", post_id=post_id, limit=limit)
        await _ensure_xhs_comments_cached([post_id], limit)

        comments = _read_xhs_comments_jsonl(post_id, limit)
        logger.info("mediacrawler_xhs_comments_done", post_id=post_id, count=len(comments))
        return comments


_adapter: MediaCrawlerAdapter | None = None


def get_adapter() -> MediaCrawlerAdapter:
    global _adapter
    if _adapter is None:
        _adapter = MediaCrawlerAdapter()
    return _adapter
