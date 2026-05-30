"""Unit tests for relevance gate (MediaCrawler submodule)."""

import sys
from pathlib import Path

MC_ROOT = Path(__file__).resolve().parents[2] / "third_party" / "MediaCrawler"
sys.path.insert(0, str(MC_ROOT))

import config  # noqa: E402
from tools.relevance_gate import (  # noqa: E402
    extract_xhs_search_snippet,
    passes,
    topic_tokens,
)


def test_topic_tokens_strip_pitfall_words():
    assert "日本签证" in topic_tokens("日本签证避雷")


def test_pitfall_query_requires_signal():
    config.ENABLE_RELEVANCE_GATE = True
    keyword = "日本签证避雷"
    assert passes(keyword, "日本签证避雷：这家旅行社拒签率很高") is True
    assert passes(keyword, "日本理发翻车体验") is False
    assert passes(keyword, "日本签证办理流程和材料") is False


def test_extract_xhs_search_snippet():
    item = {"note_card": {"display_title": "日本签证避雷", "desc": "中青旅踩坑"}}
    assert "日本签证" in extract_xhs_search_snippet(item)
