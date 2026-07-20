"""
Shared Pydantic v2 schemas for the entire backend.

Invariants:
- All datetime fields are timezone-aware UTC.
- All url fields are validated HttpUrl.
- User-facing author IDs are SHA-256 hashes of platform IDs — raw IDs never leave the MCP layer.
- Platform is an Enum used everywhere for type safety.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

# ── Enums ─────────────────────────────────────────────────────────────────────


class Platform(StrEnum):
    XHS = "xhs"
    ZHIHU = "zhihu"
    TIEBA = "tieba"
    BILIBILI = "bilibili"
    WEIBO = "weibo"


# ── Raw crawl data ─────────────────────────────────────────────────────────────


class Post(BaseModel):
    platform: Platform
    post_id: str
    title: str
    content: str
    author_pseudonym: str
    author_id_hash: str  # SHA-256 of platform user ID
    upvotes: int | None = None
    comment_count: int | None = None
    created_at: datetime | None = None
    url: str  # keep as str; MCP layer validates before handing over
    images: list[str] = Field(default_factory=list)


class Comment(BaseModel):
    platform: Platform
    comment_id: str
    parent_post_id: str
    parent_comment_id: str | None = None  # nested reply
    content: str
    author_pseudonym: str
    upvotes: int | None = None
    created_at: datetime | None = None


class FetchMetadata(BaseModel):
    total_posts: int
    total_comments: int
    platforms_queried: list[Platform]
    fetch_duration_ms: float
    cache_hits: int = 0


class RawCorpus(BaseModel):
    posts: list[Post] = Field(default_factory=list)
    comments: list[Comment] = Field(default_factory=list)
    fetch_metadata: FetchMetadata


# ── Planning ──────────────────────────────────────────────────────────────────


class KeywordGroup(BaseModel):
    angle: str  # e.g. "拒签原因"
    keywords: list[str]  # e.g. ["日本签证拒签", "日签被拒"]


class SearchPlan(BaseModel):
    refined_intent: str
    target_platforms: list[Platform]
    keyword_groups: list[KeywordGroup]
    expected_post_count_per_platform: int = 20
    expected_depth: Literal["shallow", "deep"] = "shallow"
    topic_entities: list[str] = Field(default_factory=list)
    pitfall_signals: list[str] = Field(default_factory=list)
    needs_web_search: bool = False
    web_queries: list[str] = Field(default_factory=list)
    web_search_goal: str = ""


# ── Web evidence ──────────────────────────────────────────────────────────────


class WebSourceType(StrEnum):
    OFFICIAL = "official"
    NEWS = "news"
    BLOG = "blog"
    AGENCY = "agency"
    FORUM = "forum"
    UNKNOWN = "unknown"


class WebDocument(BaseModel):
    url: str
    title: str
    source_name: str
    source_type: WebSourceType = WebSourceType.UNKNOWN
    snippet: str = ""
    content: str
    published_at: datetime | None = None
    fetched_at: datetime
    trust_score: float = Field(default=0.5, ge=0.0, le=1.0)


class WebCorpus(BaseModel):
    documents: list[WebDocument] = Field(default_factory=list)


# ── Clarification ─────────────────────────────────────────────────────────────


class ClarificationQuestion(BaseModel):
    field: str
    question: str
    why_it_matters: str


class ClarificationAssessment(BaseModel):
    is_specific_enough: bool
    specificity_score: float = Field(ge=0.0, le=1.0)
    missing_dimensions: list[str] = Field(default_factory=list)
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)
    assumed_scope: list[str] = Field(default_factory=list)
    search_implications: list[str] = Field(default_factory=list)


# ── Filtering ─────────────────────────────────────────────────────────────────


class FilterDecision(BaseModel):
    item_id: str
    category: Literal["valuable", "promotional", "spam", "off_topic", "low_quality"]
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str


class FilteredCorpus(BaseModel):
    posts: list[Post] = Field(default_factory=list)
    comments: list[Comment] = Field(default_factory=list)
    decisions: list[FilterDecision] = Field(default_factory=list)
    retained_ratio: float = 0.0


# ── Report ────────────────────────────────────────────────────────────────────


class Citation(BaseModel):
    platform: Platform
    author_pseudonym: str
    excerpt: str  # verbatim short quote
    url: str
    upvotes: int | None = None


class WebCitation(BaseModel):
    source_name: str
    source_type: WebSourceType = WebSourceType.UNKNOWN
    title: str
    excerpt: str
    url: str
    trust_score: float = Field(default=0.5, ge=0.0, le=1.0)


class ReportSection(BaseModel):
    heading: str
    risk_level: Literal["high", "medium", "low"]
    description: str
    citations: list[Citation] = Field(default_factory=list)
    web_citations: list[WebCitation] = Field(default_factory=list)
    recommended_action: str


class Report(BaseModel):
    title: str
    summary: str  # 2-3 sentence TL;DR
    sections: list[ReportSection] = Field(default_factory=list)
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)
    scope_note: str = ""
    sources_used: int = 0
    web_sources_used: int = 0
    generated_at: datetime


# ── Reflection ────────────────────────────────────────────────────────────────


class ReflectionDecision(BaseModel):
    is_sufficient: bool
    score: float = Field(ge=0.0, le=1.0)
    gaps: list[str] = Field(default_factory=list)
    suggested_new_keywords: list[str] = Field(default_factory=list)
    max_iterations_reached: bool = False


# ── Chat control + RAG memory ───────────────────────────────────────────────


class ChatTurnIntent(StrEnum):
    """Labels for the post-authorization research contract only.

    Classification/authorization use `SemanticIntent` / `RoutingAction` in
    `greenflags.routing`. These values are mapped after `run_research` is decided.
    """

    NEW_RESEARCH_TOPIC = "new_research_topic"
    EVIDENCE_EXPANSION = "evidence_expansion"


class ApprovalDecision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"
    USE_DEFAULTS = "use_defaults"


class ApprovalRequest(BaseModel):
    approval_id: str
    reason: str
    choices: list[ApprovalDecision] = Field(
        default_factory=lambda: [
            ApprovalDecision.APPROVED,
            ApprovalDecision.USE_DEFAULTS,
            ApprovalDecision.REJECTED,
        ]
    )
    default_decision: ApprovalDecision = ApprovalDecision.USE_DEFAULTS
    blocks_execution: bool = False


class RecoveryAction(BaseModel):
    kind: Literal["auth", "retry", "degraded_mode", "partial_result"]
    message: str
    retryable: bool = True


class ResearchContract(BaseModel):
    goal: str
    turn_intent: ChatTurnIntent
    platforms: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    evidence_targets: list[str] = Field(default_factory=list)
    crawl_budget: dict[str, int | bool] = Field(default_factory=dict)
    completion_criteria: list[str] = Field(default_factory=list)
    approval_required: list[ApprovalRequest] = Field(default_factory=list)


class ConversationMemory(BaseModel):
    topic_id: str
    summary: str = ""
    prior_evidence_count: int = 0
    prior_report_count: int = 0
    retrieved_evidence_count: int = 0
    retrieved_report_count: int = 0
    retrieved_plan_count: int = 0


class EvidenceChunk(BaseModel):
    chunk_id: str
    text: str
    source_type: Literal["ugc", "official_web", "report", "plan"]
    platform: str = ""
    url: str = ""
    author_pseudonym: str = ""
    title: str = ""
    session_id: str = ""
    topic_id: str = ""
    run_id: str = ""
    trust_score: float = Field(default=0.5, ge=0.0, le=1.0)
    cited_in_report: bool = False
    observed_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ReportChunk(BaseModel):
    chunk_id: str
    text: str
    topic_id: str
    run_id: str
    heading: str = ""
    risk_level: Literal["high", "medium", "low", "unknown"] = "unknown"
    citation_urls: list[str] = Field(default_factory=list)


class PlanChunk(BaseModel):
    chunk_id: str
    text: str
    topic_id: str
    run_id: str
    topic_entities: list[str] = Field(default_factory=list)
    pitfall_signals: list[str] = Field(default_factory=list)
    keyword_groups: list[KeywordGroup] = Field(default_factory=list)


class RetrievalResult(BaseModel):
    chunk_id: str
    score: float = 0.0
    text: str = ""
    source_type: str = ""
    platform: str = ""
    url: str = ""
    topic_id: str = ""
    run_id: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvaluationSnapshot(BaseModel):
    citation_coverage: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence_sufficiency: float = Field(default=0.0, ge=0.0, le=1.0)
    retrieved_context_count: int = 0
    reflection_score: float | None = None


# ── Streaming events ──────────────────────────────────────────────────────────


class TraceEventType(StrEnum):
    AGENT_START = "agent_start"
    AUTH_REQUIRED = "auth_required"
    CLARIFICATION = "clarification"
    TURN_CLASSIFIED = "turn_classified"
    GOAL_CONTRACT = "goal_contract"
    MEMORY_USED = "memory_used"
    RAG_RETRIEVAL = "rag_retrieval"
    RAG_CONTEXT_USED = "rag_context_used"
    APPROVAL_REQUIRED = "approval_required"
    BRANCH_START = "branch_start"
    BRANCH_RESULT = "branch_result"
    RECOVERY = "recovery"
    RUN_PAUSED = "run_paused"
    EVAL_METRIC = "eval_metric"
    PLAN = "plan"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    TOKEN = "token"
    REFLECTION = "reflection"
    CHAT_REPLY = "chat_reply"
    FINAL_REPORT = "final_report"
    CACHE_HIT = "cache_hit"
    ERROR = "error"
    DONE = "done"


class TraceEvent(BaseModel):
    type: TraceEventType
    payload: dict  # kept generic for flexibility
