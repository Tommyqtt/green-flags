"""Unit tests for the heuristic pre-filter."""

import pytest

from greenflags.agents.filter import _heuristic_filter, filter_node
from greenflags.schemas import FetchMetadata, KeywordGroup, Platform, Post, RawCorpus, SearchPlan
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


def _state_with_posts(posts: list[Post], plan: SearchPlan) -> dict:
    return {
        "user_query": "我想避雷办理日本签证",
        "session_id": "test-session",
        "iteration": 0,
        "current_plan": plan,
        "plan_history": [plan],
        "raw_corpus": RawCorpus(
            posts=posts,
            comments=[],
            fetch_metadata=FetchMetadata(
                total_posts=len(posts),
                total_comments=0,
                platforms_queried=[Platform.XHS],
                fetch_duration_ms=1.0,
            ),
        ),
        "filtered_corpus": None,
        "report": None,
        "reflection": None,
        "should_loop": False,
        "trace_events": [],
    }


def _visa_plan() -> SearchPlan:
    return SearchPlan(
        refined_intent="日本签证避雷",
        target_platforms=[Platform.XHS],
        keyword_groups=[KeywordGroup(angle="拒签", keywords=["日本签证避雷", "日本签证拒签"])],
        topic_entities=["日本签证"],
        pitfall_signals=["避雷", "踩坑", "拒签"],
    )


@pytest.mark.asyncio
async def test_filter_node_uses_real_classifier_path(monkeypatch):
    class FakeLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        '[{"item_id":"post:p1","category":"valuable","confidence":0.92,'
                        '"reason":"具体拒签经历"}]'
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.filter.get_llm", lambda *_args, **_kwargs: FakeLLM())

    posts = [
        Post(
            platform=Platform.XHS,
            post_id="p1",
            title="日本签证避雷",
            content="日本签证被拒，代办材料没有按领区要求准备，在职证明也有问题。",
            author_pseudonym="用户A",
            author_id_hash="hash-a",
            url="https://example.com/p1",
        ),
        Post(
            platform=Platform.XHS,
            post_id="p2",
            title="日本理发翻车",
            content="日本理发踩雷，完全不是签证相关内容。",
            author_pseudonym="用户B",
            author_id_hash="hash-b",
            url="https://example.com/p2",
        ),
    ]

    result = await filter_node(_state_with_posts(posts, _visa_plan()))
    filtered = result["filtered_corpus"]

    assert [p.post_id for p in filtered.posts] == ["p1"]
    assert any(d.item_id == "post:p2" and d.reason == "classifier omitted item" for d in filtered.decisions)
    assert filtered.retained_ratio == pytest.approx(0.5)
    assert result["trace_events"]


@pytest.mark.asyncio
async def test_filter_node_accepts_classifier_label_alias(monkeypatch):
    class AliasLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        '[{"item_id":"post:p1","label":"valuable","confidence":0.92,'
                        '"reason":"具体拒签经历"}]'
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.filter.get_llm", lambda *_args, **_kwargs: AliasLLM())

    post = Post(
        platform=Platform.XHS,
        post_id="p1",
        title="日本签证避雷",
        content="日本签证被拒，代办材料没有按领区要求准备，在职证明也有问题。",
        author_pseudonym="用户A",
        author_id_hash="hash-a",
        url="https://example.com/p1",
    )

    result = await filter_node(_state_with_posts([post], _visa_plan()))
    filtered = result["filtered_corpus"]

    assert [p.post_id for p in filtered.posts] == ["p1"]
    assert filtered.decisions[0].category == "valuable"


@pytest.mark.asyncio
async def test_filter_node_normalizes_common_category_typos(monkeypatch):
    class TypoLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        '[{"item_id":"post:p1","category":"valualbe","confidence":0.92,'
                        '"reason":"具体拒签经历"}]'
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.filter.get_llm", lambda *_args, **_kwargs: TypoLLM())

    post = Post(
        platform=Platform.XHS,
        post_id="p1",
        title="日本签证避雷",
        content="日本签证被拒，代办材料没有按领区要求准备，在职证明也有问题。",
        author_pseudonym="用户A",
        author_id_hash="hash-a",
        url="https://example.com/p1",
    )

    result = await filter_node(_state_with_posts([post], _visa_plan()))
    filtered = result["filtered_corpus"]

    assert [p.post_id for p in filtered.posts] == ["p1"]
    assert filtered.decisions[0].category == "valuable"


@pytest.mark.asyncio
async def test_filter_node_classifier_failure_retains_candidates(monkeypatch):
    class FailingLLM:
        async def ainvoke(self, _messages):
            raise RuntimeError("provider unavailable")

    monkeypatch.setattr("greenflags.agents.filter.get_llm", lambda *_args, **_kwargs: FailingLLM())

    post = Post(
        platform=Platform.XHS,
        post_id="p1",
        title="日本签证避雷",
        content="日本签证被拒，代办材料没有按领区要求准备，在职证明也有问题。",
        author_pseudonym="用户A",
        author_id_hash="hash-a",
        url="https://example.com/p1",
    )

    result = await filter_node(_state_with_posts([post], _visa_plan()))
    filtered = result["filtered_corpus"]

    assert [p.post_id for p in filtered.posts] == ["p1"]
    assert filtered.decisions[0].category == "valuable"
    assert filtered.decisions[0].reason == "classifier error"


@pytest.mark.asyncio
async def test_filter_node_backfills_relevant_posts_for_coverage(monkeypatch):
    class StrictLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "["
                        '{"item_id":"post:p1","category":"low_quality","confidence":0.8,"reason":"too narrow"},'
                        '{"item_id":"post:p2","category":"low_quality","confidence":0.8,"reason":"too narrow"},'
                        '{"item_id":"post:p3","category":"low_quality","confidence":0.8,"reason":"too narrow"},'
                        '{"item_id":"post:p4","category":"low_quality","confidence":0.8,"reason":"too narrow"}'
                        "]"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.filter.get_llm", lambda *_args, **_kwargs: StrictLLM())

    posts = [
        Post(
            platform=Platform.XHS,
            post_id=f"p{i}",
            title="日本签证避雷",
            content=f"日本签证踩坑经历 {i}，拒签、代办、材料、领区都有具体问题。",
            author_pseudonym=f"用户{i}",
            author_id_hash=f"hash-{i}",
            url=f"https://example.com/p{i}",
        )
        for i in range(1, 5)
    ]

    result = await filter_node(_state_with_posts(posts, _visa_plan()))
    filtered = result["filtered_corpus"]

    assert len(filtered.posts) == 4
    assert sum(1 for d in filtered.decisions if d.reason == "coverage safety floor") == 4
    assert filtered.retained_ratio == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_filter_node_safety_floor_can_restore_intent_gate_rejects(monkeypatch):
    class MinimalLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        '[{"item_id":"post:p1","category":"valuable","confidence":0.9,'
                        '"reason":"具体拒签经历"}]'
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.filter.get_llm", lambda *_args, **_kwargs: MinimalLLM())

    posts = [
        Post(
            platform=Platform.XHS,
            post_id="p1",
            title="日本签证避雷",
            content="日本签证被拒，代办材料没有按领区要求准备，在职证明也有问题。",
            author_pseudonym="用户A",
            author_id_hash="hash-a",
            url="https://example.com/p1",
        ),
        *[
            Post(
                platform=Platform.XHS,
                post_id=f"p{i}",
                title="办理材料提醒",
                content=f"这条经历 {i} 有具体时间线、费用争议、机构沟通和后续处理，但关键词不完全匹配。",
                author_pseudonym=f"用户{i}",
                author_id_hash=f"hash-{i}",
                url=f"https://example.com/p{i}",
            )
            for i in range(2, 5)
        ],
    ]

    result = await filter_node(_state_with_posts(posts, _visa_plan()))
    filtered = result["filtered_corpus"]

    assert len(filtered.posts) == 4
    assert any(d.item_id == "post:p2" and d.reason == "intent overlap gate" for d in filtered.decisions)
    assert sum(1 for d in filtered.decisions if d.reason == "coverage safety floor") == 3
