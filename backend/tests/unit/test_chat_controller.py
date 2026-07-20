from greenflags.agents.chat_controller import (
    build_conversation_memory,
    build_research_contract,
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


def test_research_contract_requests_nonblocking_deep_approval():
    contract = build_research_contract(
        query="帮我深挖这个租房合同坑",
        intent=ChatTurnIntent.NEW_RESEARCH_TOPIC,
        platforms=["xhs", "zhihu"],
        deep_mode=False,
        max_iterations=2,
        memory=_memory(evidence_count=3),
    )

    assert contract.approval_required
    assert contract.approval_required[0].blocks_execution is False
    assert contract.crawl_budget["deep_mode"] is False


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
