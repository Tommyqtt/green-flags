"""Web Searcher Agent Node.

Responsibility: Execute generic web searches from SearchPlan.web_queries and
return a separate WebCorpus for synthesis.
"""

from __future__ import annotations

import asyncio
import time

import structlog

from greenflags.agents.state import GraphState
from greenflags.config import get_settings
from greenflags.schemas import TraceEvent, TraceEventType, WebCorpus
from greenflags.tools import web_search
from greenflags.tools.web_search import ExtractedPage, WebSearchResult

logger = structlog.get_logger(__name__)
settings = get_settings()


def _dedupe_preserve_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result = []
    for value in values:
        normalized = value.strip()
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def _fallback_web_queries(state: GraphState) -> list[str]:
    plan = state.get("current_plan")
    query = state["user_query"]
    if not plan:
        return [query]
    topics = " ".join(plan.topic_entities[:3]) if plan.topic_entities else plan.refined_intent
    return [
        f"{topics or query} 官方 要求",
        f"{topics or query} 材料 规则",
        f"{query} 官方 指南",
    ]


def _web_queries(state: GraphState) -> list[str]:
    plan = state.get("current_plan")
    if not plan:
        return []
    queries = plan.web_queries or _fallback_web_queries(state)
    return _dedupe_preserve_order(queries)[: settings.web_search_max_queries]


async def _search_one(query: str) -> list[WebSearchResult]:
    try:
        return await web_search.search_web(query, limit=settings.web_search_results_per_query)
    except Exception as exc:
        logger.warning("web_searcher_query_failed", query=query, error=str(exc))
        return []


async def _fetch_one(result: WebSearchResult) -> ExtractedPage | None:
    try:
        page = await web_search.fetch_readable_text(result.url)
    except Exception as exc:
        logger.warning("web_searcher_fetch_failed_using_snippet", url=result.url, error=repr(exc))
        fallback_content = result.snippet or result.title
        if not fallback_content:
            return None
        return ExtractedPage(
            url=result.url,
            title=result.title,
            content=fallback_content,
            snippet=result.snippet,
        )
    snippet = page.snippet or result.snippet
    title = page.title or result.title
    return ExtractedPage(url=page.url, title=title, content=page.content, snippet=snippet)


async def web_searcher_node(state: GraphState) -> GraphState:
    """Search and extract generic web evidence for the current plan."""
    plan = state.get("current_plan")
    if not settings.web_search_enabled:
        logger.info("web_searcher_disabled")
        return {**state, "web_corpus": WebCorpus()}

    if not plan or not plan.needs_web_search:
        logger.info("web_searcher_skipped", reason="plan_does_not_need_web_search")
        return {**state, "web_corpus": WebCorpus()}

    queries = _web_queries(state)
    if not queries:
        logger.info("web_searcher_skipped", reason="no_web_queries")
        return {**state, "web_corpus": WebCorpus()}

    started = time.perf_counter()
    logger.info("web_searcher_node_start", queries=queries)

    search_results_nested = await asyncio.gather(*[_search_one(query) for query in queries])
    search_results = []
    seen_urls: set[str] = set()
    for result in [item for results in search_results_nested for item in results]:
        if result.url in seen_urls:
            continue
        seen_urls.add(result.url)
        search_results.append(result)
        if len(search_results) >= settings.web_search_max_documents:
            break

    trace_events = [
        TraceEvent(
            type=TraceEventType.TOOL_CALL,
            payload={
                "tool": "web_search",
                "queries": queries,
                "results": len(search_results),
            },
        )
    ]

    pages_raw = await asyncio.gather(*[_fetch_one(result) for result in search_results])
    pages = [page for page in pages_raw if page is not None]
    documents = web_search.documents_from_pages(pages)[: settings.web_search_max_documents]

    duration_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "web_searcher_node_done",
        queries=len(queries),
        results=len(search_results),
        documents=len(documents),
        duration_ms=duration_ms,
    )

    trace_events.append(
        TraceEvent(
            type=TraceEventType.TOOL_RESULT,
            payload={
                "tool": "web_search",
                "queries": len(queries),
                "results": len(search_results),
                "documents": len(documents),
                "duration_ms": round(duration_ms, 2),
            },
        )
    )

    return {
        **state,
        "web_corpus": WebCorpus(documents=documents),
        "trace_events": state["trace_events"] + trace_events,
    }
