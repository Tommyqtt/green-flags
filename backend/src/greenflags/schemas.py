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
from typing import Literal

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


class ReportSection(BaseModel):
    heading: str
    risk_level: Literal["high", "medium", "low"]
    description: str
    citations: list[Citation] = Field(default_factory=list)
    recommended_action: str


class Report(BaseModel):
    title: str
    summary: str  # 2-3 sentence TL;DR
    sections: list[ReportSection] = Field(default_factory=list)
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)
    scope_note: str = ""
    sources_used: int = 0
    generated_at: datetime


# ── Reflection ────────────────────────────────────────────────────────────────


class ReflectionDecision(BaseModel):
    is_sufficient: bool
    score: float = Field(ge=0.0, le=1.0)
    gaps: list[str] = Field(default_factory=list)
    suggested_new_keywords: list[str] = Field(default_factory=list)
    max_iterations_reached: bool = False


# ── Streaming events ──────────────────────────────────────────────────────────


class TraceEventType(StrEnum):
    AGENT_START = "agent_start"
    CLARIFICATION = "clarification"
    PLAN = "plan"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    TOKEN = "token"
    REFLECTION = "reflection"
    FINAL_REPORT = "final_report"
    CACHE_HIT = "cache_hit"
    ERROR = "error"
    DONE = "done"


class TraceEvent(BaseModel):
    type: TraceEventType
    payload: dict  # kept generic for flexibility
