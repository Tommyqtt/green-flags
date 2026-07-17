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
    WebCorpus,
    WebDocument,
    WebSourceType,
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
                        '"url":"https://www.xiaohongshu.com/explore/p1",'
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
        url="https://www.xiaohongshu.com/explore/p1",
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
                    '"url":"https://www.xiaohongshu.com/explore/p1",'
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
        url="https://www.xiaohongshu.com/explore/p1",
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
                        '"url":"https://www.xiaohongshu.com/explore/p1",'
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
        url="https://www.xiaohongshu.com/explore/p1",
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
                        '"url":"https://www.xiaohongshu.com/explore/p1"'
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
        url="https://www.xiaohongshu.com/explore/p1",
    )

    result = await synthesizer_node(_state_with_filtered_post(post))

    assert result["report"].sections[0].citations[0].excerpt == "代办材料没有按领区要求准备"


@pytest.mark.asyncio
async def test_synthesizer_passes_and_parses_web_evidence(monkeypatch):
    class WebEvidenceLLM:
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
                        '"summary":"用户经验和官方材料口径需要分开看。",'
                        '"sections":[{'
                        '"heading":"材料真实性和官方清单",'
                        '"risk_level":"high",'
                        '"description":"UGC 提到代办材料风险，网页材料补充了官方材料清单。",'
                        '"citations":[{'
                        '"platform":"xhs",'
                        '"author_pseudonym":"用户A",'
                        '"excerpt":"代办材料没有按领区要求准备",'
                        '"url":"https://www.xiaohongshu.com/explore/p1"'
                        "}],"
                        '"web_citations":[{'
                        '"source_name":"使领馆示例页",'
                        '"source_type":"official",'
                        '"title":"日本签证材料说明",'
                        '"excerpt":"官方材料清单和照片规格需要核对",'
                        '"url":"https://example.com/official",'
                        '"trust_score":0.95'
                        "}],"
                        '"recommended_action":"先核对官方材料清单，再判断代办建议是否可靠。"'
                        "}]} "
                    )
                },
            )()

    llm = WebEvidenceLLM()
    monkeypatch.setattr("greenflags.agents.synthesizer.get_llm", lambda *_args, **_kwargs: llm)

    post = Post(
        platform=Platform.XHS,
        post_id="p1",
        title="日本签证避雷",
        content="日本签证被拒，代办材料没有按领区要求准备。",
        author_pseudonym="用户A",
        author_id_hash="hash-a",
        url="https://www.xiaohongshu.com/explore/p1",
    )
    state = _state_with_filtered_post(post)
    state["web_corpus"] = WebCorpus(
        documents=[
            WebDocument(
                url="https://example.com/official",
                title="日本签证材料说明",
                source_name="使领馆示例页",
                source_type=WebSourceType.OFFICIAL,
                snippet="官方材料清单",
                content="官方材料清单和照片规格需要核对。",
                fetched_at="2026-06-19T00:00:00+00:00",
                trust_score=0.95,
            )
        ]
    )

    result = await synthesizer_node(state)
    user_message = llm.messages[1]["content"]

    assert "Web evidence:" in user_message
    assert "日本签证材料说明" in user_message
    assert result["report"].web_sources_used == 1
    assert result["report"].sections[0].web_citations[0].source_type == WebSourceType.OFFICIAL


@pytest.mark.asyncio
async def test_synthesizer_recovers_misclassified_web_citations(monkeypatch):
    class MisclassifiedWebLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "{"
                        '"title":"NBA门票避雷",'
                        '"summary":"网页来源被误放进 citations 时也不应崩溃。",'
                        '"sections":[{'
                        '"heading":"购票渠道",'
                        '"risk_level":"medium",'
                        '"description":"第三方票务存在加价风险。",'
                        '"citations":[{'
                        '"platform":"globalgameguide",'
                        '"author_pseudonym":"Global Game Guide",'
                        '"excerpt":"只通过官方渠道购票更安全",'
                        '"url":"https://example.com/nba-tickets"'
                        "}],"
                        '"web_citations":[],'
                        '"recommended_action":"优先使用官方票务渠道。"'
                        "}]} "
                    )
                },
            )()

    monkeypatch.setattr(
        "greenflags.agents.synthesizer.get_llm",
        lambda *_args, **_kwargs: MisclassifiedWebLLM(),
    )

    state = _state_with_filtered_post(
        Post(
            platform=Platform.XHS,
            post_id="p1",
            title="NBA门票避雷",
            content="第三方票务加价很严重。",
            author_pseudonym="用户A",
            author_id_hash="hash-a",
            url="https://www.xiaohongshu.com/explore/p1",
        )
    )
    state["web_corpus"] = WebCorpus(
        documents=[
            WebDocument(
                url="https://example.com/nba-tickets",
                title="NBA ticket guide",
                source_name="globalgameguide",
                source_type=WebSourceType.BLOG,
                snippet="只通过官方渠道购票更安全",
                content="只通过官方渠道购票更安全。",
                fetched_at="2026-06-19T00:00:00+00:00",
                trust_score=0.6,
            )
        ]
    )

    result = await synthesizer_node(state)

    assert result["report"].sections[0].citations == []
    assert len(result["report"].sections[0].web_citations) == 1
    assert result["report"].sections[0].web_citations[0].source_name == "globalgameguide"


@pytest.mark.asyncio
async def test_synthesizer_drops_platform_citation_with_wrong_domain(monkeypatch):
    class WrongDomainCitationLLM:
        async def ainvoke(self, _messages):
            return type(
                "Resp",
                (),
                {
                    "content": (
                        "{"
                        '"title":"日本签证社保避雷",'
                        '"summary":"错误域名不应作为 UGC citation 通过。",'
                        '"sections":[{'
                        '"heading":"社保断缴",'
                        '"risk_level":"medium",'
                        '"description":"网页资料被模型误标成微博引用。",'
                        '"citations":[{'
                        '"platform":"weibo",'
                        '"author_pseudonym":"某博客",'
                        '"excerpt":"上海领区相对更看重社保连续性",'
                        '"url":"https://www.sohu.com/a/996026701_122224263"'
                        "}],"
                        '"web_citations":[],'
                        '"recommended_action":"核对领区材料要求。"}]}'
                    )
                },
            )()

    monkeypatch.setattr(
        "greenflags.agents.synthesizer.get_llm",
        lambda *_args, **_kwargs: WrongDomainCitationLLM(),
    )
    state = _state_with_filtered_post(
        Post(
            platform=Platform.XHS,
            post_id="p1",
            title="日本签证社保避雷",
            content="社保断缴要补材料。",
            author_pseudonym="用户A",
            author_id_hash="hash-a",
            url="https://www.xiaohongshu.com/explore/p1",
        )
    )

    result = await synthesizer_node(state)

    assert result["report"].sections[0].citations == []
