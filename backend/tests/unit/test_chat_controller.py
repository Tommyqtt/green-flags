from greenflags.agents.chat_controller import (
    build_chitchat_reply,
    build_conversation_memory,
    build_research_contract,
    classify_turn,
)
from greenflags.schemas import ChatTurnIntent, RetrievalResult
from greenflags.storage.research_workspace import WorkspaceContext


def _memory(evidence_count: int = 0, report_count: int = 0) -> WorkspaceContext:
    return WorkspaceContext(
        topic_id="topic-1",
        summary="prior context",
        evidence_count=evidence_count,
        report_count=report_count,
    )


def test_classify_new_topic_without_memory():
    intent, confidence, reason = classify_turn(
        "我想避雷办理日本签证",
        topic_id=None,
        memory=_memory(),
    )

    assert intent == ChatTurnIntent.NEW_RESEARCH_TOPIC
    assert confidence > 0
    assert reason


def test_classify_greeting_without_memory_is_chitchat():
    intent, confidence, _reason = classify_turn(
        "hi",
        topic_id=None,
        memory=_memory(),
    )

    assert intent == ChatTurnIntent.CHITCHAT
    assert confidence > 0


def test_classify_greeting_with_topic_memory_is_still_chitchat():
    """A thank-you mid-conversation must not re-trigger the crawl loop."""
    intent, _confidence, _reason = classify_turn(
        "谢谢",
        topic_id="topic-1",
        memory=_memory(evidence_count=4),
    )

    assert intent == ChatTurnIntent.CHITCHAT


def test_classify_follow_up_with_topic_memory():
    intent, _confidence, _reason = classify_turn(
        "银行流水呢？",
        topic_id="topic-1",
        memory=_memory(evidence_count=4),
    )

    assert intent == ChatTurnIntent.FOLLOW_UP_REFINEMENT


def test_classify_evidence_expansion_with_topic_memory():
    intent, _confidence, _reason = classify_turn(
        "补充更多证据和来源",
        topic_id="topic-1",
        memory=_memory(evidence_count=4),
    )

    assert intent == ChatTurnIntent.EVIDENCE_EXPANSION


def test_research_contract_requests_nonblocking_deep_approval():
    contract = build_research_contract(
        query="帮我深挖这个租房合同坑",
        intent=ChatTurnIntent.FOLLOW_UP_REFINEMENT,
        platforms=["xhs", "zhihu"],
        deep_mode=False,
        max_iterations=2,
        memory=_memory(evidence_count=3),
    )

    assert contract.approval_required
    assert contract.approval_required[0].blocks_execution is False
    assert contract.crawl_budget["deep_mode"] is False


def test_build_chitchat_reply_is_nonempty():
    assert build_chitchat_reply()


def test_conversation_memory_counts_retrieved_context():
    memory = build_conversation_memory(
        topic_id="topic-1",
        workspace_context=_memory(evidence_count=5, report_count=2),
        retrieved_evidence=[RetrievalResult(chunk_id="a"), RetrievalResult(chunk_id="b")],
        retrieved_reports=[RetrievalResult(chunk_id="r")],
        retrieved_plans=[],
    )

    assert memory.prior_evidence_count == 5
    assert memory.prior_report_count == 2
    assert memory.retrieved_evidence_count == 2
    assert memory.retrieved_report_count == 1
