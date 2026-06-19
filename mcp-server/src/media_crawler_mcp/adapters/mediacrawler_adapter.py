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
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

import structlog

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


def _env_flag(name: str, *, default: str = "true") -> bool:
    return os.getenv(name, default).lower() in ("1", "true", "yes")


def _comments_during_search_enabled() -> bool:
    """Fetch comments in the same browser session as keyword search (avoids a second Chrome)."""
    return _env_flag("MEDIACRAWLER_COMMENTS_DURING_SEARCH", default="false")


def _max_comments_per_note() -> int:
    return max(1, int(os.getenv("MEDIACRAWLER_MAX_COMMENTS_PER_NOTE", "20")))


def _browser_launch_timeout() -> int:
    return max(5, int(os.getenv("MEDIACRAWLER_BROWSER_LAUNCH_TIMEOUT", "15")))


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


def _hash_user_id(user_id: str) -> str:
    return hashlib.sha256(user_id.encode()).hexdigest()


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


def _jsonl_line_count(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open(encoding="utf-8") as handle:
        return sum(1 for _ in handle)


def _configure_xhs(keywords: list[str] | str, limit_per_keyword: int, **kwargs: Any) -> None:
    """Set MediaCrawler config globals for an XHS keyword search."""
    import config as mc_config

    keyword_list = _cap_keywords(_normalize_keywords(keywords))
    if not keyword_list:
        raise ValueError("At least one keyword is required for XHS search")

    xhs_cookie = os.getenv("MEDIACRAWLER_XHS_COOKIE", "").strip()

    mc_config.PLATFORM = "xhs"
    mc_config.LOGIN_TYPE = "cookie" if xhs_cookie else "qrcode"
    mc_config.COOKIES = xhs_cookie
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
    # QR login needs a visible browser; headless CDP often fails and breaks scan detection.
    headless = os.getenv("MEDIACRAWLER_HEADLESS", "false").lower() in ("1", "true", "yes")
    if mc_config.LOGIN_TYPE == "qrcode":
        headless = False
    mc_config.HEADLESS = headless
    mc_config.CDP_HEADLESS = headless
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
    async with _crawler_browser_lock:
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
    return {
        "platform": platform,
        "comment_id": raw.get("comment_id") or raw.get("id", ""),
        "parent_post_id": parent_post_id,
        "parent_comment_id": raw.get("parent_comment_id"),
        "content": raw.get("content") or raw.get("text", ""),
        "author_pseudonym": raw.get("nickname") or raw.get("author_name", "匿名"),
        "upvotes": raw.get("like_count") or raw.get("upvote_count"),  # like_count is the actual like counter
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

    xhs_cookie = os.getenv("MEDIACRAWLER_XHS_COOKIE", "").strip()
    note_urls = [
        f"https://www.xiaohongshu.com/explore/{post_id}"
        f"?xsec_token={xsec_token}&xsec_source=pc_search"
        for post_id, xsec_token in note_specs
        if post_id and xsec_token
    ]
    if not note_urls:
        raise ValueError("No valid note URLs for detail comment fetch")

    mc_config.PLATFORM = "xhs"
    mc_config.LOGIN_TYPE = "cookie" if xhs_cookie else "qrcode"
    mc_config.COOKIES = xhs_cookie
    mc_config.CRAWLER_TYPE = "detail"
    mc_config.SAVE_DATA_OPTION = "jsonl"
    mc_config.ENABLE_GET_COMMENTS = True
    mc_config.CRAWLER_MAX_COMMENTS_COUNT_SINGLENOTES = max_comments
    mc_config.ENABLE_CDP_MODE = True
    mc_config.CDP_CONNECT_EXISTING = False
    mc_config.BROWSER_LAUNCH_TIMEOUT = _browser_launch_timeout()
    mc_config.SAVE_LOGIN_STATE = True
    headless = os.getenv("MEDIACRAWLER_HEADLESS", "false").lower() in ("1", "true", "yes")
    if mc_config.LOGIN_TYPE == "qrcode":
        headless = False
    mc_config.HEADLESS = headless
    mc_config.CDP_HEADLESS = headless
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

    zhihu_cookie = os.getenv("MEDIACRAWLER_ZHIHU_COOKIE", "").strip()

    mc_config.PLATFORM = "zhihu"
    mc_config.LOGIN_TYPE = "cookie" if zhihu_cookie else "qrcode"
    mc_config.COOKIES = zhihu_cookie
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
    headless = os.getenv("MEDIACRAWLER_HEADLESS", "false").lower() in ("1", "true", "yes")
    if mc_config.LOGIN_TYPE == "qrcode":
        headless = False
    mc_config.HEADLESS = headless
    mc_config.CDP_HEADLESS = headless


async def _run_zhihu_crawler(phase: str = "zhihu crawl") -> None:
    """Run MediaCrawler Zhihu; writes results to data/zhihu/jsonl/."""
    async with _crawler_browser_lock:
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

    tieba_cookie = os.getenv("MEDIACRAWLER_TIEBA_COOKIE", "").strip()

    mc_config.PLATFORM = "tieba"
    mc_config.LOGIN_TYPE = "cookie" if tieba_cookie else "qrcode"
    mc_config.COOKIES = tieba_cookie
    mc_config.CRAWLER_TYPE = "search"
    mc_config.KEYWORDS = ",".join(keyword_list)
    mc_config.CRAWLER_MAX_NOTES_COUNT = _cap_limit_per_keyword(limit_per_keyword)
    mc_config.ENABLE_GET_COMMENTS = False
    mc_config.SAVE_DATA_OPTION = "jsonl"
    mc_config.ENABLE_CDP_MODE = True
    mc_config.CDP_CONNECT_EXISTING = False
    mc_config.BROWSER_LAUNCH_TIMEOUT = _browser_launch_timeout()
    mc_config.SAVE_LOGIN_STATE = True
    headless = os.getenv("MEDIACRAWLER_HEADLESS", "false").lower() in ("1", "true", "yes")
    if mc_config.LOGIN_TYPE == "qrcode":
        headless = False
    mc_config.HEADLESS = headless
    mc_config.CDP_HEADLESS = headless


async def _run_tieba_crawler(phase: str = "tieba crawl") -> None:
    """Run MediaCrawler Tieba; writes results to data/tieba/jsonl/."""
    async with _crawler_browser_lock:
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
    async with _crawler_browser_lock:
        _configure_xhs_detail_batch(note_specs, max_comments=limit_per_post)
        phase = f"comments for {len(note_specs)} note(s)"
        await _run_xhs_crawler_unlocked(phase)
        still_missing = [pid for pid in missing if not _read_xhs_comments_jsonl(pid, 1)]
    return still_missing


_PLATFORM_COOKIE_ENV: dict[str, str] = {
    "xhs": "MEDIACRAWLER_XHS_COOKIE",
    "zhihu": "MEDIACRAWLER_ZHIHU_COOKIE",
    "tieba": "MEDIACRAWLER_TIEBA_COOKIE",
    "bilibili": "MEDIACRAWLER_BILIBILI_COOKIE",
}
# Platforms with a real code path in _raw_search_batch
_WIRED_PLATFORMS = frozenset({"xhs", "zhihu", "tieba"})


def _has_saved_session(platform: str) -> bool:
    """Return True if a Playwright browser_data dir contains a Cookies file."""
    browser_data = _MC_PATH / "browser_data"
    candidates = [
        browser_data / f"cdp_{platform}_user_data_dir" / "Default" / "Cookies",
        browser_data / f"{platform}_user_data_dir" / "Default" / "Cookies",
    ]
    return any(p.exists() and p.stat().st_size > 0 for p in candidates)


class MediaCrawlerAdapter:
    """Async adapter over MediaCrawler's platform-specific crawlers."""

    def platform_status(self, platform: str) -> str:
        """Return truthful readiness: 'ok', 'unavailable', 'stub', or 'error: ...'."""
        if not _MC_PATH.exists():
            return "unavailable"
        if platform not in _WIRED_PLATFORMS:
            return "stub"
        cookie = os.getenv(_PLATFORM_COOKIE_ENV.get(platform, ""), "").strip()
        if cookie or _has_saved_session(platform):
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
        lock = _get_lock(platform)
        async with lock:
            keyword_list = _cap_keywords(_normalize_keywords(keywords))
            if not keyword_list:
                return []
            try:
                raw_posts = await self._raw_search_batch(
                    platform,
                    keyword_list,
                    limit_per_keyword,
                    **kwargs,
                )
                await asyncio.sleep(_RATE_LIMIT_DELAY)
                return [_sanitize_post(p, platform) for p in raw_posts]
            except Exception as exc:
                logger.warning(
                    "mediacrawler_search_batch_failed",
                    platform=platform,
                    keywords=keyword_list,
                    error=str(exc),
                )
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
            async with _crawler_browser_lock:
                _configure_xhs(keyword_list, limit_per_keyword, **kwargs)
                before_line = _jsonl_line_count(_search_contents_jsonl_path("xhs"))
                await _run_xhs_crawler_unlocked(phase=f"search ({', '.join(keyword_list)})")
                posts = _read_xhs_jsonl(keyword_list, limit_per_keyword, since_line=before_line)
            logger.info("mediacrawler_xhs_search_done", keywords=keyword_list, count=len(posts))
            return posts

        if platform == "zhihu":
            logger.info("mediacrawler_zhihu_search_start", keywords=keyword_list, limit_per_keyword=limit_per_keyword)
            async with _crawler_browser_lock:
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
            async with _crawler_browser_lock:
                _configure_tieba(keyword_list, limit_per_keyword)
                before_line = _jsonl_line_count(_search_contents_jsonl_path("tieba"))
                await _run_tieba_crawler_unlocked(phase=f"tieba search ({', '.join(keyword_list)})")
                posts = _read_tieba_jsonl(keyword_list, limit_per_keyword, since_line=before_line)
            logger.info("mediacrawler_tieba_search_done", keywords=keyword_list, count=len(posts))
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
        if platform != "xhs":
            return []
        if not _MC_PATH.exists():
            logger.warning("mediacrawler_path_missing", path=str(_MC_PATH))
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
