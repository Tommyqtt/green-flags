"""Unit tests for eval runner and judge helpers."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from greenflags.eval.judges import score_report
from greenflags.eval.runner import load_corpus_fixtures, run_cached_dataset, run_dataset
from greenflags.eval.web_evidence import (
    build_extractive_report,
    compare_web_answer_coverage,
    compare_web_evidence_coverage,
    load_web_fixtures,
)
from greenflags.schemas import (
    Citation,
    FetchMetadata,
    FilteredCorpus,
    Platform,
    RawCorpus,
    ReflectionDecision,
    Report,
    ReportSection,
)


def _report() -> Report:
    return Report(
        title="日本签证避雷",
        summary="材料真实性和代办风险需要重点核对。",
        sections=[
            ReportSection(
                heading="材料造假风险",
                risk_level="high",
                description="帖子提到代办材料不真实会带来拒签风险。",
                citations=[
                    Citation(
                        platform=Platform.XHS,
                        author_pseudonym="用户A",
                        excerpt="代办材料没有按领区要求准备",
                        url="https://example.com/p1",
                    )
                ],
                recommended_action="逐项核对领区材料要求。",
            )
        ],
        sources_used=1,
        generated_at=datetime.now(tz=UTC),
    )


@pytest.mark.asyncio
async def test_score_report_none_returns_zero_scaffold():
    result = await score_report(
        query="我想避雷办理日本签证",
        expected_topics=["拒签红线"],
        min_citations=1,
        report=None,
    )

    assert result["topic_coverage"] == 0.0
    assert result["missing_topics"] == ["拒签红线"]


@pytest.mark.asyncio
async def test_score_report_repairs_malformed_judge_json(monkeypatch):
    class RepairingJudge:
        def __init__(self):
            self.calls = 0

        async def ainvoke(self, _messages):
            self.calls += 1
            content = '{"topic_coverage":0.5 "specificity":0.8}'
            if self.calls > 1:
                content = (
                    '{'
                    '"topic_coverage":0.5,'
                    '"specificity":0.8,'
                    '"total_citations":1,'
                    '"citation_density":1.0,'
                    '"found_topics":["材料造假"],'
                    '"missing_topics":["领区差异"],'
                    '"judge_notes":"覆盖部分主题"'
                    "}"
                )
            return type("Resp", (), {"content": content})()

    judge = RepairingJudge()
    monkeypatch.setattr("greenflags.eval.judges.get_judge_llm", lambda: judge)

    result = await score_report(
        query="我想避雷办理日本签证",
        expected_topics=["材料造假", "领区差异"],
        min_citations=1,
        report=_report(),
    )

    assert judge.calls == 2
    assert result["topic_coverage"] == 0.5


@pytest.mark.asyncio
async def test_run_dataset_includes_reflection_metadata(monkeypatch, tmp_path):
    from greenflags.routing.research_entry import (
        ChatPolicyGrantFactory,
        ExplicitInvocationGrantFactory,
        ResearchEntryFacade,
        ResearchEntryRepository,
    )
    from greenflags.storage.research_workspace import ResearchWorkspaceStore

    class FakeGraph:
        async def ainvoke(self, _state, _config):
            return {
                "report": _report(),
                "iteration": 2,
                "plan_history": [object(), object()],
                "reflection": ReflectionDecision(
                    is_sufficient=True,
                    score=0.8,
                    gaps=[],
                    suggested_new_keywords=[],
                    max_iterations_reached=False,
                ),
            }

    monkeypatch.setattr("greenflags.eval.runner.build_graph", lambda _command: FakeGraph())
    monkeypatch.setattr(
        "greenflags.eval.runner.load_dataset",
        lambda _dataset, query_ids=None: [
            {
                "id": "sample_001",
                "query": "sample",
                "expected_topics": ["topic"],
                "min_citations": 1,
            }
        ],
    )

    async def fake_score_report(**_kwargs):
        return {
            "topic_coverage": 1.0,
            "specificity": 1.0,
            "total_citations": 1,
            "citation_density": 1.0,
            "found_topics": ["topic"],
            "missing_topics": [],
            "judge_notes": "ok",
        }

    monkeypatch.setattr("greenflags.eval.runner.score_report", fake_score_report)
    async def fake_close_mcp_client():
        return None

    monkeypatch.setattr("greenflags.eval.runner.close_mcp_client", fake_close_mcp_client)

    repository = ResearchEntryRepository(
        ResearchWorkspaceStore(tmp_path / "eval-workspace.sqlite3")
    )
    monkeypatch.setattr(
        "greenflags.eval.runner.build_research_entry_components",
        lambda: (
            repository,
            ChatPolicyGrantFactory(repository),
            ExplicitInvocationGrantFactory(repository),
            ResearchEntryFacade(repository),
        ),
    )

    results = await run_dataset("v1")

    assert results[0]["iterations"] == 2
    assert results[0]["plan_count"] == 2
    assert results[0]["reflection_triggered"] is True
    assert results[0]["max_iterations_reached"] is False


def test_load_corpus_fixtures_reads_ci_fixture():
    fixtures = load_corpus_fixtures("v1_ci")

    assert "jp_visa_001" in fixtures
    assert fixtures["jp_visa_001"].posts
    assert fixtures["jp_visa_001"].fetch_metadata.cache_hits == 1


def test_load_web_fixtures_reads_web_impact_fixture():
    fixtures = load_web_fixtures("web_impact_v1")

    assert "jp_visa_web_001" in fixtures
    assert fixtures["jp_visa_web_001"].documents
    assert fixtures["jp_visa_web_001"].documents[0].source_type.value == "official"


def test_compare_web_evidence_coverage_shows_positive_lift():
    result = compare_web_evidence_coverage("web_impact_v1")

    assert result["query_count"] == 3
    assert result["mean_combined_coverage"] > result["mean_ugc_coverage"]
    assert result["mean_coverage_delta"] > 0
    assert result["improved_query_count"] == 3


def test_build_extractive_report_uses_web_citations_for_web_only_topics():
    dataset_item = {
        "query": "我想避雷日本签证办理中常见踩坑点",
        "expected_topics": ["材料造假", "官方材料清单"],
    }
    ugc = load_corpus_fixtures("web_impact_v1")["jp_visa_web_001"]
    web = load_web_fixtures("web_impact_v1")["jp_visa_web_001"]

    report = build_extractive_report(
        query=dataset_item["query"],
        expected_topics=dataset_item["expected_topics"],
        ugc_corpus=ugc,
        web_corpus=web,
    )

    official_section = next(section for section in report.sections if section.heading == "官方材料清单")
    assert not official_section.citations
    assert official_section.web_citations
    assert official_section.web_citations[0].source_type.value == "official"


def test_compare_web_answer_coverage_shows_positive_lift():
    result = compare_web_answer_coverage("web_impact_v1")

    assert result["query_count"] == 3
    assert result["mean_combined_answer_coverage"] > result["mean_ugc_answer_coverage"]
    assert result["mean_answer_coverage_delta"] > 0
    assert result["improved_query_count"] == 3
    assert all(row["combined_web_citations"] > 0 for row in result["rows"])


@pytest.mark.asyncio
async def test_run_cached_dataset_uses_fixture_path(monkeypatch):
    corpus = RawCorpus(
        posts=[],
        comments=[],
        fetch_metadata=FetchMetadata(
            total_posts=0,
            total_comments=0,
            platforms_queried=[],
            fetch_duration_ms=0.0,
            cache_hits=1,
        ),
    )

    monkeypatch.setattr(
        "greenflags.eval.runner.load_dataset",
        lambda _dataset, query_ids=None: [
            {
                "id": "sample_001",
                "query": "sample",
                "expected_topics": ["topic"],
                "min_citations": 1,
            }
        ],
    )
    monkeypatch.setattr("greenflags.eval.runner.load_corpus_fixtures", lambda _fixture: {"sample_001": corpus})

    async def fake_filter_node(state):
        return {**state, "filtered_corpus": FilteredCorpus(posts=[], comments=[])}

    async def fake_embedder_node(state):
        return state

    async def fake_synthesizer_node(state):
        return {**state, "report": _report()}

    async def fake_score_report(**_kwargs):
        return {
            "topic_coverage": 1.0,
            "specificity": 1.0,
            "total_citations": 1,
            "citation_density": 1.0,
            "found_topics": ["topic"],
            "missing_topics": [],
            "judge_notes": "ok",
        }

    def fail_build_graph():
        raise AssertionError("cached eval must not build the live graph")

    monkeypatch.setattr("greenflags.eval.runner.filter_node", fake_filter_node)
    monkeypatch.setattr("greenflags.eval.runner.embedder_node", fake_embedder_node)
    monkeypatch.setattr("greenflags.eval.runner.synthesizer_node", fake_synthesizer_node)
    monkeypatch.setattr("greenflags.eval.runner.score_report", fake_score_report)
    monkeypatch.setattr("greenflags.eval.runner.build_graph", fail_build_graph)

    results = await run_cached_dataset("v1_ci", fixture="v1_ci")

    assert results[0]["fixture"] == "v1_ci"
    assert results[0]["reflection_triggered"] is False
    assert results[0]["topic_coverage"] == 1.0
