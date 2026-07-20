"""Research-contract helpers used after routing authorizes a crawl.

Classification and crawl authorization live in `greenflags.routing`
(`TurnSupervisor` + `RoutingPolicy`). This module only builds the visible
research contract and conversation-memory summary for authorized research turns.
"""

from __future__ import annotations

import hashlib

from greenflags.schemas import (
    ApprovalRequest,
    ChatTurnIntent,
    ConversationMemory,
    ResearchContract,
    RetrievalResult,
)
from greenflags.storage.research_workspace import WorkspaceContext

_DEEP_TERMS = ("深挖", "深度", "deep crawl", "deep research", "全面爬", "多爬")


def build_research_contract(
    *,
    query: str,
    intent: ChatTurnIntent,
    platforms: list[str],
    deep_mode: bool,
    max_iterations: int,
    memory: WorkspaceContext,
) -> ResearchContract:
    """Build the visible contract that explains what the agent will try to do."""

    assumptions = [
        "默认以中文 UGC 避雷经验为主，并用官方/网页来源校准流程性事实。",
        "不会把用户个案当作普遍规律；结论需要引用或标注证据不足。",
    ]
    evidence_targets = [
        "找到可引用的真实 UGC 经历或评论",
        "区分推广/低质内容与有用经验",
        "补充官方或较可信网页来源来校准流程性信息",
    ]
    completion_criteria = [
        "每个报告章节至少有一条 UGC 或网页引用",
        "明确标出高风险事项与可执行建议",
        "反思分数达到阈值或达到迭代上限后说明缺口",
    ]

    if intent is ChatTurnIntent.EVIDENCE_EXPANSION:
        evidence_targets.append("优先补充不同平台、不同作者或不同来源类型的证据。")
    if memory.evidence_count:
        assumptions.append(f"已检测到 {memory.evidence_count} 条 topic 证据，会先做语义检索再决定是否新增爬取。")

    approval_required: list[ApprovalRequest] = []
    normalized = query.lower()
    if any(term in normalized for term in _DEEP_TERMS) and not deep_mode:
        approval_required.append(
            ApprovalRequest(
                approval_id=_approval_id(query, "deep_crawl"),
                reason="用户表达了深挖意图，但当前未开启 deep_mode；本轮先按浅层预算执行。",
                blocks_execution=False,
            )
        )

    return ResearchContract(
        goal=query.strip(),
        turn_intent=intent,
        platforms=platforms,
        assumptions=assumptions,
        evidence_targets=evidence_targets,
        crawl_budget={
            "deep_mode": deep_mode,
            "max_iterations": max_iterations,
            "platform_count": len(platforms),
        },
        completion_criteria=completion_criteria,
        approval_required=approval_required,
    )


def build_conversation_memory(
    *,
    topic_id: str,
    workspace_context: WorkspaceContext,
    retrieved_evidence: list[RetrievalResult],
    retrieved_reports: list[RetrievalResult] | None = None,
    retrieved_plans: list[RetrievalResult] | None = None,
) -> ConversationMemory:
    """Summarize durable memory and semantic retrieval counts for trace/UI."""

    return ConversationMemory(
        topic_id=topic_id,
        summary=workspace_context.summary,
        prior_evidence_count=workspace_context.evidence_count,
        prior_report_count=workspace_context.report_count,
        retrieved_evidence_count=len(retrieved_evidence),
        retrieved_report_count=len(retrieved_reports or []),
        retrieved_plan_count=len(retrieved_plans or []),
    )


def _approval_id(query: str, kind: str) -> str:
    raw = f"{kind}\x1f{query.strip()}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]
