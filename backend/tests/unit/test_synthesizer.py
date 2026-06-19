"""Unit tests for Synthesizer output parsing."""

from __future__ import annotations

import pytest

from greenflags.agents.synthesizer import synthesizer_node
from greenflags.schemas import (
    ClarificationAssessment,
    ClarificationQuestion,
    FetchMetadata,
    FilteredCorpus,
    KeywordGroup,
    Platform,
    Post,
    RawCorpus,
    SearchPlan,
)


def _state_with_filtered_post(post: Post) -> dict:
    plan = SearchPlan(
        refined_intent="日本签证避雷",
        target_platforms=[Platform.XHS],
        keyword_groups=[KeywordGroup(angle="拒签", keywords=["日本签证避雷"])],
        topic_entities=["日本签证"],
        pitfall_signals=["避雷", "拒签"],
    )
    return {
        "user_query": "我想避雷办理日本签证",
        "session_id": "test-session",
        "iteration": 0,
        "current_plan": plan,
        "plan_history": [plan],
        "raw_corpus": RawCorpus(
            posts=[post],
            comments=[],
            fetch_metadata=FetchMetadata(
                total_posts=1,
                total_comments=0,
                platforms_queried=[Platform.XHS],
                fetch_duration_ms=1.0,
            ),
        ),
        "filtered_corpus": FilteredCorpus(posts=[post], comments=[], decisions=[], retained_ratio=1.0),
        "report": None,
        "reflection": None,
        "should_loop": False,
        "trace_events": [],
    }


@pytest.mark.asyncio
async def test_synthesizer_tolerates_fenced_json_and_control_chars(monkeypatch):
    class FencedLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "```json\n"
                        '{'
                        '"title":"日本签证避雷",'
                        '"summary":"材料要真实。\n领区要求要核对。",'
                        '"sections":[{'
                        '"heading":"材料造假风险",'
                        '"risk_level":"high",'
                        '"description":"帖子提到代办材料不真实会带来拒签风险。",'
                        '"citations":[{'
                        '"platform":"xhs",'
                        '"author_pseudonym":"用户A",'
                        '"excerpt":"代办材料没有按领区要求准备",'
                        '"url":"https://example.com/p1",'
                        '"upvotes":null'
                        "}],"
                        '"recommended_action":"逐项核对领区材料要求，不要交虚假证明。"'
                        "}]} "
                        "\n```"
                    )
                },
            )()

    monkeypatch.setattr("greenflags.agents.synthesizer.get_llm", lambda *_args, **_kwargs: FencedLLM())

    post = Post(
        platform=Platform.XHS,
        post_id="p1",
        title="日本签证避雷",
        content="日本签证被拒，代办材料没有按领区要求准备，在职证明也有问题。",
        author_pseudonym="用户A",
        author_id_hash="hash-a",
        url="https://example.com/p1",
    )

    result = await synthesizer_node(_state_with_filtered_post(post))

    assert result["report"].title == "日本签证避雷"
    assert result["report"].sections[0].citations[0].excerpt == "代办材料没有按领区要求准备"
    assert result["trace_events"]


@pytest.mark.asyncio
async def test_synthesizer_repairs_malformed_json_once(monkeypatch):
    class RepairingLLM:
        def __init__(self):
            self.calls = 0

        async def ainvoke(self, _messages):
            self.calls += 1
            content = (
                '{"title":"日本签证避雷","summary":"材料要真实","sections":[{"heading":"材料造假风险" '
                '"risk_level":"high"}]}'
            )
            if self.calls > 1:
                content = (
                    '{'
                    '"title":"日本签证避雷",'
                    '"summary":"材料要真实。",'
                    '"sections":[{'
                    '"heading":"材料造假风险",'
                    '"risk_level":"high",'
                    '"description":"帖子提到代办材料不真实会带来拒签风险。",'
                    '"citations":[{'
                    '"platform":"xhs",'
                    '"author_pseudonym":"用户A",'
                    '"excerpt":"代办材料没有按领区要求准备",'
                    '"url":"https://example.com/p1",'
                    '"upvotes":null'
                    "}],"
                    '"recommended_action":"逐项核对领区材料要求，不要交虚假证明。"'
                    "}]} "
                )
            return type("Resp", (), {"content": content})()

    llm = RepairingLLM()
    monkeypatch.setattr("greenflags.agents.synthesizer.get_llm", lambda *_args, **_kwargs: llm)

    post = Post(
        platform=Platform.XHS,
        post_id="p1",
        title="日本签证避雷",
        content="日本签证被拒，代办材料没有按领区要求准备，在职证明也有问题。",
        author_pseudonym="用户A",
        author_id_hash="hash-a",
        url="https://example.com/p1",
    )

    result = await synthesizer_node(_state_with_filtered_post(post))

    assert llm.calls == 2
    assert result["report"].sections[0].heading == "材料造假风险"


@pytest.mark.asyncio
async def test_synthesizer_attaches_clarification_questions(monkeypatch):
    class CapturingLLM:
        def __init__(self):
            self.messages = []

        async def ainvoke(self, messages):
            self.messages = messages
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "{"
                        '"title":"日本签证避雷",'
                        '"summary":"先按普通旅游签证场景总结，个人职业和资金情况会影响重点。",'
                        '"sections":[{'
                        '"heading":"资金证明风险",'
                        '"risk_level":"high",'
                        '"description":"帖子提到材料和在职证明问题会影响申请。",'
                        '"citations":[{'
                        '"platform":"xhs",'
                        '"author_pseudonym":"用户A",'
                        '"excerpt":"在职证明也有问题",'
                        '"url":"https://example.com/p1",'
                        '"upvotes":null'
                        "}],"
                        '"recommended_action":"按自身职业和流水情况核对材料。"'
                        "}]} "
                    )
                },
            )()

    llm = CapturingLLM()
    monkeypatch.setattr("greenflags.agents.synthesizer.get_llm", lambda *_args, **_kwargs: llm)

    post = Post(
        platform=Platform.XHS,
        post_id="p1",
        title="日本签证避雷",
        content="日本签证被拒，代办材料没有按领区要求准备，在职证明也有问题。",
        author_pseudonym="用户A",
        author_id_hash="hash-a",
        url="https://example.com/p1",
    )
    state = _state_with_filtered_post(post)
    state["clarification_assessment"] = ClarificationAssessment(
        is_specific_enough=False,
        specificity_score=0.35,
        missing_dimensions=["职业/在读状态", "资金证明"],
        clarification_questions=[
            ClarificationQuestion(
                field="occupation_finances",
                question="你的职业/在读状态和资金证明是什么情况？",
                why_it_matters="不同身份材料风险不同。",
            )
        ],
        assumed_scope=["先按普通日本旅游签证检索"],
        search_implications=["补充检索自由职业流水、在职证明、资金证明角度"],
    )

    result = await synthesizer_node(state)
    user_message = llm.messages[1]["content"]

    assert "Clarification context" in user_message
    assert result["report"].scope_note == "先按普通日本旅游签证检索"
    assert result["report"].clarification_questions[0].field == "occupation_finances"


@pytest.mark.asyncio
async def test_synthesizer_tolerates_citation_without_excerpt_key(monkeypatch):
    class AlternateCitationLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "{"
                        '"title":"日本签证避雷",'
                        '"summary":"材料要真实。",'
                        '"sections":[{'
                        '"heading":"材料造假风险",'
                        '"risk_level":"high",'
                        '"description":"帖子提到代办材料不真实会带来拒签风险。",'
                        '"citations":[{'
                        '"platform":"xhs",'
                        '"author_pseudonym":"用户A",'
                        '"quote":"代办材料没有按领区要求准备",'
                        '"url":"https://example.com/p1"'
                        "}],"
                        '"recommended_action":"逐项核对领区材料要求。"'
                        "}]} "
                    )
                },
            )()

    monkeypatch.setattr(
        "greenflags.agents.synthesizer.get_llm",
        lambda *_args, **_kwargs: AlternateCitationLLM(),
    )

    post = Post(
        platform=Platform.XHS,
        post_id="p1",
        title="日本签证避雷",
        content="日本签证被拒，代办材料没有按领区要求准备。",
        author_pseudonym="用户A",
        author_id_hash="hash-a",
        url="https://example.com/p1",
    )

    result = await synthesizer_node(_state_with_filtered_post(post))

    assert result["report"].sections[0].citations[0].excerpt == "代办材料没有按领区要求准备"
