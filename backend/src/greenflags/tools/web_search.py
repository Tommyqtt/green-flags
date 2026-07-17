"""Generic web search and extraction helpers for WebRAG."""

from __future__ import annotations

import html
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx
import structlog

from greenflags.config import get_settings
from greenflags.schemas import WebDocument, WebSourceType

logger = structlog.get_logger(__name__)
settings = get_settings()


@dataclass(frozen=True)
class WebSearchResult:
    title: str
    url: str
    snippet: str = ""


@dataclass(frozen=True)
class ExtractedPage:
    url: str
    title: str
    content: str
    snippet: str = ""


class _DuckDuckGoHTMLParser(HTMLParser):
    """Small parser for DuckDuckGo's no-JS HTML result page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[WebSearchResult] = []
        self._in_result_link = False
        self._in_snippet = False
        self._current_title: list[str] = []
        self._current_url = ""
        self._current_snippet: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = {key: value or "" for key, value in attrs}
        class_name = attrs_dict.get("class", "")
        if tag == "a" and "result__a" in class_name:
            self._flush_pending_result()
            self._in_result_link = True
            self._current_url = _clean_duckduckgo_url(attrs_dict.get("href", ""))
            self._current_title = []
            self._current_snippet = []
        elif "result__snippet" in class_name:
            self._in_snippet = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_result_link:
            self._in_result_link = False
        elif self._in_snippet:
            self._in_snippet = False
            self._flush_pending_result()

    def handle_data(self, data: str) -> None:
        if self._in_result_link:
            self._current_title.append(data)
        elif self._in_snippet:
            self._current_snippet.append(data)

    def close(self) -> None:
        super().close()
        self._flush_pending_result()

    def _flush_pending_result(self) -> None:
        title = _clean_text(" ".join(self._current_title))
        url = self._current_url.strip()
        snippet = _clean_text(" ".join(self._current_snippet))
        if title and url:
            candidate = WebSearchResult(title=title, url=url, snippet=snippet)
            if candidate not in self.results:
                self.results.append(candidate)
        self._current_title = []
        self._current_url = ""
        self._current_snippet = []


class _ReadableHTMLParser(HTMLParser):
    """Extract title/meta/body-ish text without adding a heavy dependency."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "canvas", "template"}
    _TEXT_TAGS = {
        "article",
        "main",
        "section",
        "p",
        "li",
        "td",
        "th",
        "h1",
        "h2",
        "h3",
        "h4",
        "blockquote",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.meta_description = ""
        self.text_parts: list[str] = []
        self._skip_depth = 0
        self._in_title = False
        self._text_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = {key.lower(): value or "" for key, value in attrs}
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
        if tag == "meta":
            name = attrs_dict.get("name", "").lower()
            prop = attrs_dict.get("property", "").lower()
            if name == "description" or prop == "og:description":
                self.meta_description = attrs_dict.get("content", "")
        if tag in self._TEXT_TAGS:
            self._text_depth += 1

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
            return
        if tag == "title":
            self._in_title = False
        if tag in self._TEXT_TAGS and self._text_depth:
            self._text_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
        elif self._text_depth:
            text = _clean_text(data)
            if len(text) >= 2:
                self.text_parts.append(text)

    @property
    def title(self) -> str:
        return _clean_text(" ".join(self.title_parts))

    @property
    def content(self) -> str:
        return _clean_text("\n".join(self.text_parts))


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def _clean_duckduckgo_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(html.unescape(url))
    query = parse_qs(parsed.query)
    if "uddg" in query and query["uddg"]:
        return unquote(query["uddg"][0])
    return url


def _source_name(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host.removeprefix("www.") or "unknown"


def classify_source(url: str, title: str = "") -> WebSourceType:
    host = urlparse(url).netloc.lower()
    text = f"{host} {title}".lower()
    if any(token in host for token in (".gov", "go.jp", "gov.cn", "mofa.go.jp", "emb-japan.go.jp")):
        return WebSourceType.OFFICIAL
    if any(token in text for token in ("news", "新闻", "reuters", "apnews", "bbc", "财新", "澎湃")):
        return WebSourceType.NEWS
    if any(token in text for token in ("agency", "visa", "签证中心", "旅行社", "中介", "代办")):
        return WebSourceType.AGENCY
    if any(token in text for token in ("forum", "bbs", "reddit", "tieba", "论坛")):
        return WebSourceType.FORUM
    if any(token in text for token in ("blog", "guide", "指南", "攻略")):
        return WebSourceType.BLOG
    return WebSourceType.UNKNOWN


def trust_score_for(source_type: WebSourceType) -> float:
    return {
        WebSourceType.OFFICIAL: 0.95,
        WebSourceType.NEWS: 0.8,
        WebSourceType.BLOG: 0.6,
        WebSourceType.AGENCY: 0.55,
        WebSourceType.FORUM: 0.45,
        WebSourceType.UNKNOWN: 0.5,
    }[source_type]


async def search_web(query: str, *, limit: int = 5) -> list[WebSearchResult]:
    """Search the public web with the configured provider."""
    if not settings.web_search_enabled or settings.web_search_provider == "disabled":
        return []
    if settings.web_search_provider != "duckduckgo_html":
        raise ValueError(f"Unsupported web search provider: {settings.web_search_provider}")
    return await search_duckduckgo_html(query, limit=limit)


async def search_duckduckgo_html(query: str, *, limit: int = 5) -> list[WebSearchResult]:
    """Search DuckDuckGo's HTML endpoint; no API key required."""
    url = f"https://duckduckgo.com/html/?q={quote_plus(query)}"
    timeout = httpx.Timeout(settings.web_search_timeout_seconds)
    headers = {"User-Agent": settings.web_search_user_agent}
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
        response = await client.get(url)
        response.raise_for_status()
    parser = _DuckDuckGoHTMLParser()
    parser.feed(response.text)
    parser.close()
    return parser.results[:limit]


async def fetch_readable_text(url: str) -> ExtractedPage:
    """Fetch a page and extract readable text."""
    timeout = httpx.Timeout(settings.web_search_timeout_seconds)
    headers = {"User-Agent": settings.web_search_user_agent}
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
        response = await client.get(url)
        response.raise_for_status()
    parser = _ReadableHTMLParser()
    parser.feed(response.text)
    parser.close()
    title = parser.title or _source_name(str(response.url))
    snippet = _clean_text(parser.meta_description)
    return ExtractedPage(url=str(response.url), title=title, content=parser.content, snippet=snippet)


def documents_from_pages(pages: Iterable[ExtractedPage]) -> list[WebDocument]:
    """Convert extracted pages into typed WebDocument objects."""
    documents = []
    seen_urls: set[str] = set()
    for page in pages:
        if not page.content or page.url in seen_urls:
            continue
        seen_urls.add(page.url)
        source_type = classify_source(page.url, page.title)
        documents.append(
            WebDocument(
                url=page.url,
                title=page.title,
                source_name=_source_name(page.url),
                source_type=source_type,
                snippet=page.snippet,
                content=page.content[:4000],
                fetched_at=datetime.now(UTC),
                trust_score=trust_score_for(source_type),
            )
        )
    return documents
