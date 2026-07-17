"""Unit tests for generic Web Searcher node."""

from __future__ import annotations

from greenflags.agents.web_searcher import web_searcher_node
from greenflags.schemas import KeywordGroup, Platform, SearchPlan, WebSourceType
from greenflags.tools.web_search import (
    ExtractedPage,
    WebSearchResult,
    classify_source,
    documents_from_pages,
)


def _state(needs_web_search: bool = True) -> dict:
    plan = SearchPlan(
        refined_intent="日本签证避雷",
        target_platforms=[Platform.XHS],
        keyword_groups=[KeywordGroup(angle="材料", keywords=["日本签证材料避雷"])],
        needs_web_search=needs_web_search,
        web_queries=["日本旅游签证 材料 官方", "日本签证 领区 要求"],
        web_search_goal="补充官方材料要求",
    )
    return {
        "user_query": "我想避雷日本签证办理中常见踩坑点",
        "session_id": "test-session",
        "requested_platforms": ["xhs"],
        "iteration": 0,
        "clarification_assessment": None,
        "current_plan": plan,
        "plan_history": [plan],
        "raw_corpus": None,
        "filtered_corpus": None,
        "web_corpus": None,
        "report": None,
        "reflection": None,
        "should_loop": False,
        "trace_events": [],
    }


async def test_web_searcher_skips_when_plan_does_not_need_web_search():
    result = await web_searcher_node(_state(needs_web_search=False))

    assert result["web_corpus"].documents == []


async def test_web_searcher_returns_web_corpus(monkeypatch):
    async def fake_search_web(query: str, *, limit: int):
        return [
            WebSearchResult(
                title=f"{query} result",
                url="https://www.mofa.go.jp/example",
                snippet="官方材料清单",
            )
        ]

    async def fake_fetch_readable_text(url: str):
        return ExtractedPage(
            url=url,
            title="日本签证材料说明",
            snippet="官方材料清单",
            content="官方材料清单、领区管辖要求和照片规格需要核对。",
        )

    monkeypatch.setattr("greenflags.agents.web_searcher.settings.web_search_max_queries", 1)
    monkeypatch.setattr("greenflags.agents.web_searcher.settings.web_search_results_per_query", 2)
    monkeypatch.setattr("greenflags.agents.web_searcher.settings.web_search_max_documents", 2)
    monkeypatch.setattr("greenflags.agents.web_searcher.web_search.search_web", fake_search_web)
    monkeypatch.setattr("greenflags.agents.web_searcher.web_search.fetch_readable_text", fake_fetch_readable_text)

    result = await web_searcher_node(_state())
    documents = result["web_corpus"].documents

    assert len(documents) == 1
    assert documents[0].source_type == WebSourceType.OFFICIAL
    assert "官方材料清单" in documents[0].content
    assert any(event.payload.get("tool") == "web_search" for event in result["trace_events"])


async def test_web_searcher_uses_search_snippet_when_fetch_fails(monkeypatch):
    async def fake_search_web(_query: str, *, limit: int):
        return [
            WebSearchResult(
                title="关于旅游签证申请所需资料和签证费等",
                url="https://www.cn.emb-japan.go.jp/itpr_zh/20190101.html",
                snippet="官方材料清单和签证费说明。",
            )
        ]

    async def fake_fetch_readable_text(_url: str):
        raise RuntimeError("403 forbidden")

    monkeypatch.setattr("greenflags.agents.web_searcher.settings.web_search_max_queries", 1)
    monkeypatch.setattr("greenflags.agents.web_searcher.settings.web_search_max_documents", 2)
    monkeypatch.setattr("greenflags.agents.web_searcher.web_search.search_web", fake_search_web)
    monkeypatch.setattr("greenflags.agents.web_searcher.web_search.fetch_readable_text", fake_fetch_readable_text)

    result = await web_searcher_node(_state())
    documents = result["web_corpus"].documents

    assert len(documents) == 1
    assert documents[0].source_type == WebSourceType.OFFICIAL
    assert documents[0].content == "官方材料清单和签证费说明。"


def test_documents_from_pages_classifies_and_dedupes():
    pages = [
        ExtractedPage(
            url="https://www.gov.cn/test",
            title="官方指南",
            snippet="官方",
            content="投诉渠道和合同示范文本",
        ),
        ExtractedPage(
            url="https://www.gov.cn/test",
            title="重复页面",
            snippet="",
            content="重复",
        ),
    ]

    documents = documents_from_pages(pages)

    assert len(documents) == 1
    assert documents[0].source_type == WebSourceType.OFFICIAL
    assert documents[0].trust_score == 0.95


def test_classify_source_handles_agency_and_news():
    assert classify_source("https://example.com/visa-service", "签证代办指南") == WebSourceType.AGENCY
    assert classify_source("https://news.example.com/article", "新闻") == WebSourceType.NEWS
