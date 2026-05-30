"""Unit tests for the heuristic pre-filter."""

import pytest

from greenflags.agents.filter import _heuristic_filter
from greenflags.schemas import KeywordGroup, Platform, SearchPlan
from greenflags.tools.relevance import passes_heuristic_intent


@pytest.mark.parametrize("content,expected", [
    ("这个签证代办机构太黑了，押金一分不退！", True),
    ("好", False),  # too short
    ("http://spam.com buy now http://spam2.com click here http://spam3.com", False),  # link dense
    ("😍😍😍😍😍😍😍😍😍😍买买买", False),  # emoji heavy
    ("申请的时候领区很重要，我在上海申请被拒了但北京的朋友顺利通过", True),
])
def test_heuristic_filter(content: str, expected: bool):
    assert _heuristic_filter(content) == expected


def test_intent_heuristic_pitfall_vs_off_topic():
    plan = SearchPlan(
        refined_intent="日本签证避雷",
        target_platforms=[Platform.XHS],
        keyword_groups=[KeywordGroup(angle="拒签", keywords=["日本签证避雷"])],
        topic_entities=["日本签证"],
        pitfall_signals=["避雷", "踩坑"],
    )
    assert passes_heuristic_intent(
        "日本签证避雷：这家旅行社拒签率很高",
        user_query="我想避雷办理日本签证",
        plan=plan,
    )
    assert not passes_heuristic_intent(
        "日本理发翻车，剪发像开盲盒",
        user_query="我想避雷办理日本签证",
        plan=plan,
    )
