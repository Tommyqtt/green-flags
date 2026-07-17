"""Unit tests for Pydantic schemas."""

from datetime import UTC, datetime

import pytest

from greenflags.schemas import (
    Citation,
    Comment,
    FilterDecision,
    KeywordGroup,
    Platform,
    Post,
    Report,
    ReportSection,
    SearchPlan,
    WebCitation,
    WebCorpus,
    WebDocument,
    WebSourceType,
)


def test_platform_enum():
    assert Platform("xhs") == Platform.XHS
    assert Platform("zhihu") == Platform.ZHIHU


def test_post_model():
    post = Post(
        platform=Platform.XHS,
        post_id="abc123",
        title="日本签证避雷",
        content="内容",
        author_pseudonym="用户A",
        author_id_hash="deadbeef",
        url="https://www.xiaohongshu.com/explore/abc123",
    )
    assert post.platform == Platform.XHS
    assert post.images == []


def test_comment_model():
    comment = Comment(
        platform=Platform.ZHIHU,
        comment_id="c001",
        parent_post_id="p001",
        content="踩坑了",
        author_pseudonym="知乎用户B",
    )
    assert comment.parent_comment_id is None


def test_search_plan():
    plan = SearchPlan(
        refined_intent="用户想了解办理日本签证的踩坑点",
        target_platforms=[Platform.XHS, Platform.ZHIHU],
        keyword_groups=[
            KeywordGroup(angle="拒签原因", keywords=["日本签证拒签", "日签被拒"]),
        ],
    )
    assert plan.expected_depth == "shallow"
    assert len(plan.keyword_groups) == 1


def test_search_plan_intent_fields():
    plan = SearchPlan(
        refined_intent="用户想了解办理日本签证的踩坑点",
        target_platforms=[Platform.XHS],
        keyword_groups=[KeywordGroup(angle="拒签原因", keywords=["日本签证避雷"])],
        topic_entities=["日本签证"],
        pitfall_signals=["避雷", "踩坑"],
    )
    assert plan.topic_entities == ["日本签证"]
    assert "避雷" in plan.pitfall_signals


def test_search_plan_web_fields_default_to_disabled():
    plan = SearchPlan(
        refined_intent="用户想了解办理日本签证的踩坑点",
        target_platforms=[Platform.XHS],
        keyword_groups=[KeywordGroup(angle="拒签原因", keywords=["日本签证避雷"])],
    )

    assert plan.needs_web_search is False
    assert plan.web_queries == []


def test_web_corpus_model():
    corpus = WebCorpus(
        documents=[
            WebDocument(
                url="https://example.com/official",
                title="日本签证材料说明",
                source_name="使领馆示例页",
                source_type=WebSourceType.OFFICIAL,
                snippet="官方材料清单",
                content="官方材料清单和照片规格需要核对。",
                fetched_at=datetime.now(tz=UTC),
                trust_score=0.95,
            )
        ]
    )

    assert corpus.documents[0].source_type == WebSourceType.OFFICIAL
    assert corpus.documents[0].trust_score == 0.95


def test_filter_decision_confidence_range():
    with pytest.raises(Exception):
        FilterDecision(item_id="x", category="valuable", confidence=1.5, reason="test")


def test_report_model():
    report = Report(
        title="日本签证避雷指南",
        summary="签证有几个主要踩坑点。",
        sections=[
            ReportSection(
                heading="拒签红线",
                risk_level="high",
                description="材料造假是最高风险。",
                citations=[
                    Citation(
                        platform=Platform.XHS,
                        author_pseudonym="用户A",
                        excerpt="我因为流水造假直接五年内禁止入境",
                        url="https://xiaohongshu.com/explore/abc",
                    )
                ],
                web_citations=[
                    WebCitation(
                        source_name="使领馆示例页",
                        source_type=WebSourceType.OFFICIAL,
                        title="日本签证材料说明",
                        excerpt="官方材料清单",
                        url="https://example.com/official",
                        trust_score=0.95,
                    )
                ],
                recommended_action="务必提供真实材料",
            )
        ],
        sources_used=10,
        web_sources_used=1,
        generated_at=datetime.now(tz=UTC),
    )
    assert report.sections[0].risk_level == "high"
    assert report.sections[0].web_citations[0].source_type == WebSourceType.OFFICIAL
