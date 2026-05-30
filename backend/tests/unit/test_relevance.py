"""Unit tests for lexical relevance scoring."""


from greenflags.schemas import KeywordGroup, Platform, Post, SearchPlan
from greenflags.tools.relevance import (
    dedupe_posts,
    is_pitfall_query,
    passes_heuristic_intent,
    score_text,
    topic_tokens_from_plan,
)


def _sample_plan() -> SearchPlan:
    return SearchPlan(
        refined_intent="了解日本签证办理中的踩坑点",
        target_platforms=[Platform.XHS],
        keyword_groups=[
            KeywordGroup(angle="拒签原因", keywords=["日本签证避雷", "日签被拒"]),
        ],
        topic_entities=["日本签证"],
        pitfall_signals=["避雷", "踩坑", "拒签"],
    )


def test_pitfall_query_detection():
    plan = _sample_plan()
    assert is_pitfall_query("我想避雷办理日本签证", plan) is True
    assert is_pitfall_query("日本签证办理流程", None) is False


def test_relevant_snippet_scores_higher():
    plan = _sample_plan()
    relevant = score_text(
        "日本签证避雷：中青旅代办被拒签，在职证明有问题",
        user_query="我想避雷办理日本签证",
        plan=plan,
    )
    off_topic = score_text(
        "日本理发豪赌，剪发翻车",
        user_query="我想避雷办理日本签证",
        plan=plan,
    )
    assert relevant > off_topic


def test_passes_heuristic_intent():
    plan = _sample_plan()
    assert passes_heuristic_intent(
        "日签被拒，千万不要找这家代办",
        user_query="我想避雷办理日本签证",
        plan=plan,
    )
    assert not passes_heuristic_intent(
        "日本药妆购物分享",
        user_query="我想避雷办理日本签证",
        plan=plan,
    )


def test_topic_tokens_from_plan():
    plan = _sample_plan()
    tokens = topic_tokens_from_plan(plan)
    assert "日本签证" in tokens
    assert "拒签原因" in tokens


def test_dedupe_posts():
    posts = [
        Post(
            platform=Platform.XHS,
            post_id="abc",
            title="t",
            content="c",
            author_pseudonym="u",
            author_id_hash="h",
            url="http://example.com",
        ),
        Post(
            platform=Platform.XHS,
            post_id="abc",
            title="t2",
            content="c2",
            author_pseudonym="u",
            author_id_hash="h",
            url="http://example.com",
        ),
    ]
    assert len(dedupe_posts(posts)) == 1
