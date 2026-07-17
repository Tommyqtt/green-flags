"""Chat turn controller for research-oriented conversations.

This module keeps the chat control surface deterministic and cheap: it decides
what kind of turn the user sent, builds the visible research contract, and
summarizes durable topic memory before the LangGraph research pipeline runs.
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

_EVIDENCE_EXPANSION_TERMS = (
    "更多来源",
    "更多证据",
    "补充证据",
    "展开来源",
    "source",
    "citation",
    "evidence",
    "sources",
)
_REPORT_QA_TERMS = (
    "总结",
    "改写",
    "翻译",
    "列成",
    "表格",
    "只看",
    "高风险",
    "引用",
    "哪里提到",
    "why",
    "summarize",
    "rewrite",
    "translate",
)
_UNSUPPORTED_TERMS = ("写代码", "代码实现", "编程", "画图", "做海报", "生成图片")
_DEEP_TERMS = ("深挖", "深度", "deep crawl", "deep research", "全面爬", "多爬")

# Small talk that carries no research signal. Matched against the normalized turn
# (stripped, lowercased, trailing punctuation removed) so a bare "hi" never
# routes into a research intent and triggers a crawl.
_CHITCHAT_TERMS = (
    "hi",
    "hello",
    "hey",
    "yo",
    "sup",
    "test",
    "测试",
    "你好",
    "您好",
    "早",
    "早上好",
    "中午好",
    "下午好",
    "晚上好",
    "晚安",
    "嗨",
    "在吗",
    "在不在",
    "谢谢",
    "感谢",
    "thanks",
    "thank you",
    "ok",
    "okay",
    "好的",
    "嗯",
    "哦",
    "haha",
    "呵呵",
    "哈哈",
    "拜拜",
    "bye",
)
_CHITCHAT_STRIP_CHARS = " \t\n。！？，,.!?~～"


def _looks_like_chitchat(normalized: str) -> bool:
    """True when the turn is greeting/filler with no research signal.

    Only a small, explicit vocabulary qualifies — anything with real content
    (a topic, a question, a domain) falls through to research routing instead.
    """

    bare = normalized.strip(_CHITCHAT_STRIP_CHARS)
    return bare in _CHITCHAT_TERMS


def classify_turn(query: str, *, topic_id: str | None, memory: WorkspaceContext) -> tuple[ChatTurnIntent, float, str]:
    """Classify a user turn with transparent heuristics.

    The controller should prefer useful research routing over premature refusal,
    but a research/crawl loop should only ever start when the turn clearly
    carries research intent — greetings and small talk must not trigger it.
    """

    normalized = query.strip().lower()
    has_topic_memory = bool(topic_id or memory.evidence_count or memory.report_count)

    if not normalized:
        return ChatTurnIntent.UNSUPPORTED, 0.9, "empty query"
    if _looks_like_chitchat(normalized):
        return ChatTurnIntent.CHITCHAT, 0.85, "greeting or small talk, no research signal"
    if any(term in normalized for term in _UNSUPPORTED_TERMS):
        return ChatTurnIntent.UNSUPPORTED, 0.72, "request is outside Green Flags research scope"
    if has_topic_memory and any(term in normalized for term in _EVIDENCE_EXPANSION_TERMS):
        return ChatTurnIntent.EVIDENCE_EXPANSION, 0.78, "asks to expand or inspect evidence"
    if has_topic_memory and any(term in normalized for term in _REPORT_QA_TERMS):
        return ChatTurnIntent.REPORT_TRANSFORM_OR_QA, 0.74, "asks about an existing report or citations"
    if has_topic_memory and len(normalized) <= 80:
        return ChatTurnIntent.FOLLOW_UP_REFINEMENT, 0.68, "short turn inside an existing topic"
    return ChatTurnIntent.NEW_RESEARCH_TOPIC, 0.7, "starts a research topic"


def build_chitchat_reply() -> str:
    """A short, on-brand reply for greetings/small talk that skips the crawl loop."""

    return (
        "你好！我是绿旗助手，专注帮你在小红书、知乎等平台上做「避雷」研究。\n\n"
        "告诉我你想避雷的具体场景，我会去检索真实评论并整理成带引用的报告，例如：\n"
        "- 「我想避雷办理日本旅游签证」\n"
        "- 「租房合同避雷，重点看押金和退租纠纷」"
    )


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

    if intent is ChatTurnIntent.FOLLOW_UP_REFINEMENT:
        assumptions.append("这是同一主题的追问，会优先复用当前 topic 的已保存证据。")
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
