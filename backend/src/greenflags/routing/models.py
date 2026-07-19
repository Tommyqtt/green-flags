"""Versioned contracts for semantic classification and route decisions.

The classifier contract intentionally cannot express a final action or any
research side effect.  RoutingPolicy combines it with validated context and a
separate memory assessment to produce the only action-bearing model.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class SemanticIntent(StrEnum):
    PRODUCT_HELP = "product_help"
    PITFALL_RESEARCH = "pitfall_research"
    CONTEXTUAL_FOLLOW_UP = "contextual_follow_up"
    EVIDENCE_EXPANSION = "evidence_expansion"
    REPORT_QA = "report_qa"
    UNRELATED = "unrelated"
    UNKNOWN = "unknown"


class RoutingAction(StrEnum):
    INTRODUCE_PRODUCT = "introduce_product"
    CLARIFY = "clarify"
    OFFER_RESEARCH = "offer_research"
    ANSWER_FROM_MEMORY = "answer_from_memory"
    START_NEW_SESSION = "start_new_session"
    RUN_RESEARCH = "run_research"


class TopicRelation(StrEnum):
    NO_ACTIVE_TOPIC = "no_active_topic"
    SAME_TOPIC = "same_topic"
    NEW_SUBJECT = "new_subject"
    AMBIGUOUS = "ambiguous"


class MemoryState(StrEnum):
    SUFFICIENT = "sufficient"
    INSUFFICIENT = "insufficient"
    UNKNOWN = "unknown"


class ReasonCode(StrEnum):
    PRODUCT_HELP = "product_help"
    UNRELATED_GUIDANCE = "unrelated_guidance"
    LOW_CONFIDENCE = "low_confidence"
    UNKNOWN_INTENT = "unknown_intent"
    INVALID_CONTEXT = "invalid_context"
    TOPIC_RELATION_AMBIGUOUS = "topic_relation_ambiguous"
    NEW_SUBJECT_SCOPE_TRANSITION = "new_subject_scope_transition"
    RESEARCH_SUBJECT_REQUIRED = "research_subject_required"
    RESEARCH_REQUEST_NOT_EXPLICIT = "research_request_not_explicit"
    RESEARCH_AUTHORIZED = "research_authorized"
    FOLLOW_UP_TOPIC_REQUIRED = "follow_up_topic_required"
    FOLLOW_UP_MEMORY_SUFFICIENT = "follow_up_memory_sufficient"
    FOLLOW_UP_MEMORY_INSUFFICIENT = "follow_up_memory_insufficient"
    FOLLOW_UP_MEMORY_UNKNOWN = "follow_up_memory_unknown"
    EXPANSION_AUTHORIZED = "expansion_authorized"
    EXPANSION_CORRELATION_REQUIRED = "expansion_correlation_required"
    REPORT_MEMORY_SUFFICIENT = "report_memory_sufficient"
    REPORT_MEMORY_UNAVAILABLE = "report_memory_unavailable"


class CorrelationRequirement(StrEnum):
    NONE = "none"
    CLARIFICATION_REPLY = "clarification_reply"
    RESEARCH_OFFER_REPLY = "research_offer_reply"


class _ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TurnClassification(_ContractModel):
    schema_version: Literal["turn-classification-v1"] = "turn-classification-v1"
    semantic_intent: SemanticIntent
    confidence: float = Field(ge=0.0, le=1.0)
    candidate_subject: str | None = None
    topic_relation_hint: TopicRelation
    explicit_research_request: bool = False
    classifier_version: str
    diagnostics: tuple[str, ...] = ()

    @field_validator("candidate_subject", mode="before")
    @classmethod
    def normalize_subject(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        normalized = " ".join(value.strip().split())
        return normalized or None

    @field_validator("classifier_version")
    @classmethod
    def require_classifier_version(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("classifier_version must be nonblank")
        return normalized


class ResolvedContext(_ContractModel):
    schema_version: Literal["resolved-context-v1"] = "resolved-context-v1"
    session_id: str
    active_topic_id: str | None = None
    active_topic_subject: str | None = None
    active_topic_summary: str = ""
    active_topic_entities: tuple[str, ...] = ()
    recent_turns: tuple[str, ...] = ()
    reply_correlation_valid: bool = False
    topic_ownership_validated: bool = True

    @field_validator("session_id")
    @classmethod
    def require_session_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("session_id must be nonblank")
        return normalized

    @field_validator("active_topic_id", "active_topic_subject", mode="before")
    @classmethod
    def normalize_optional_text(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        normalized = " ".join(value.strip().split())
        return normalized or None

    @model_validator(mode="after")
    def validate_topic_ownership(self) -> ResolvedContext:
        if self.active_topic_id is not None and not self.topic_ownership_validated:
            raise ValueError("active topic ownership must be validated")
        return self


class MemoryAssessment(_ContractModel):
    schema_version: Literal["memory-assessment-v1"] = "memory-assessment-v1"
    state: MemoryState
    coverage_reasons: tuple[str, ...] = ()
    selected_artifact_ids: tuple[str, ...] = ()
    memory_assessment_id: str

    @field_validator("memory_assessment_id")
    @classmethod
    def require_assessment_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("memory_assessment_id must be nonblank")
        return normalized

    @model_validator(mode="after")
    def require_selected_memory(self) -> MemoryAssessment:
        if self.state is MemoryState.SUFFICIENT and not self.selected_artifact_ids:
            raise ValueError("sufficient memory must identify selected artifacts")
        return self


class PolicyInput(_ContractModel):
    schema_version: Literal["routing-policy-input-v1"] = "routing-policy-input-v1"
    classification: TurnClassification
    context: ResolvedContext
    memory_assessment: MemoryAssessment | None = None


class RouteDecision(_ContractModel):
    schema_version: Literal["route-decision-v1"] = "route-decision-v1"
    decision_id: str
    router_version: str
    action: RoutingAction
    reason_code: ReasonCode
    selected_session_id: str
    selected_topic_id: str | None = None
    selected_subject: str | None = None
    correlation_requirement: CorrelationRequirement = CorrelationRequirement.NONE
    user_message: str

    @field_validator("decision_id", "router_version", "selected_session_id", "user_message")
    @classmethod
    def require_nonblank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("decision fields must be nonblank")
        return normalized
