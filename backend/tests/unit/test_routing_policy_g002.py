"""TTD contract and policy tests for Ultragoal G002."""

from __future__ import annotations

import ast
import inspect
from itertools import product

import pytest
from pydantic import ValidationError

from greenflags.routing.models import (
    MemoryAssessment,
    MemoryState,
    PolicyInput,
    ReasonCode,
    ResolvedContext,
    RoutingAction,
    SemanticIntent,
    TopicRelation,
    TurnClassification,
)
from greenflags.routing.policy import RoutingPolicy


def _classification(
    intent: SemanticIntent,
    *,
    confidence: float = 0.9,
    subject: str | None = "租房押金",
    relation: TopicRelation = TopicRelation.SAME_TOPIC,
    explicit: bool = False,
) -> TurnClassification:
    return TurnClassification(
        semantic_intent=intent,
        confidence=confidence,
        candidate_subject=subject,
        topic_relation_hint=relation,
        explicit_research_request=explicit,
        classifier_version="test-classifier-v1",
        diagnostics=("fixture",),
    )


def _context(
    *,
    active_topic: bool = True,
    active_subject: str | None = "租房押金",
    reply_correlation_valid: bool = False,
) -> ResolvedContext:
    return ResolvedContext(
        session_id="session-1",
        active_topic_id="topic-1" if active_topic else None,
        active_topic_subject=active_subject if active_topic else None,
        active_topic_summary="押金与退租纠纷" if active_topic else "",
        active_topic_entities=("押金", "退租") if active_topic else (),
        recent_turns=("租房合同避坑",) if active_topic else (),
        reply_correlation_valid=reply_correlation_valid,
        topic_ownership_validated=True,
    )


def _memory(state: MemoryState) -> MemoryAssessment:
    return MemoryAssessment(
        state=state,
        coverage_reasons=("fixture",),
        selected_artifact_ids=("report-1",) if state is MemoryState.SUFFICIENT else (),
        memory_assessment_id=f"memory-{state.value}",
    )


def _decide(
    classification: TurnClassification,
    *,
    context: ResolvedContext | None = None,
    memory: MemoryAssessment | None = None,
):
    return RoutingPolicy().decide(
        PolicyInput(
            classification=classification,
            context=context or _context(),
            memory_assessment=memory,
        )
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("semantic_intent", "invented_intent"),
        ("topic_relation_hint", "invented_relation"),
    ],
)
def test_classification_rejects_unknown_codes(field: str, value: str) -> None:
    payload = _classification(SemanticIntent.PRODUCT_HELP).model_dump()
    payload[field] = value

    with pytest.raises(ValidationError):
        TurnClassification.model_validate(payload)


@pytest.mark.parametrize("confidence", [-0.01, 1.01])
def test_classification_confidence_is_bounded(confidence: float) -> None:
    with pytest.raises(ValidationError):
        _classification(SemanticIntent.UNKNOWN, confidence=confidence)


@pytest.mark.parametrize(
    "forbidden_field",
    ["action", "memory_sufficient", "run_id", "cache_key", "tool", "crawler"],
)
def test_classifier_output_cannot_set_policy_or_side_effect_fields(forbidden_field: str) -> None:
    payload = _classification(SemanticIntent.PITFALL_RESEARCH).model_dump()
    payload[forbidden_field] = "forbidden"

    with pytest.raises(ValidationError):
        TurnClassification.model_validate(payload)


def test_policy_input_does_not_accept_ad_hoc_memory_state() -> None:
    with pytest.raises(ValidationError):
        PolicyInput(
            classification=_classification(SemanticIntent.CONTEXTUAL_FOLLOW_UP),
            context=_context(),
            memory_assessment=None,
            memory_sufficient=True,
        )


def test_context_rejects_unvalidated_topic_ownership() -> None:
    with pytest.raises(ValidationError):
        ResolvedContext(
            session_id="session-1",
            active_topic_id="topic-owned-by-another-session",
            topic_ownership_validated=False,
        )


@pytest.mark.parametrize(
    ("intent", "relation", "explicit", "memory_state"),
    product(SemanticIntent, TopicRelation, (False, True), (None, *MemoryState)),
)
def test_policy_is_total_over_the_control_plane_matrix(
    intent: SemanticIntent,
    relation: TopicRelation,
    explicit: bool,
    memory_state: MemoryState | None,
) -> None:
    active_topic = relation is not TopicRelation.NO_ACTIVE_TOPIC
    decision = _decide(
        _classification(
            intent,
            relation=relation,
            explicit=explicit,
        ),
        context=_context(active_topic=active_topic),
        memory=_memory(memory_state) if memory_state else None,
    )

    assert isinstance(decision.action, RoutingAction)
    assert isinstance(decision.reason_code, ReasonCode)


@pytest.mark.parametrize(
    ("classification", "context", "memory", "expected_action", "expected_reason"),
    [
        (
            _classification(
                SemanticIntent.PRODUCT_HELP,
                subject=None,
                relation=TopicRelation.NO_ACTIVE_TOPIC,
            ),
            _context(active_topic=False),
            None,
            RoutingAction.INTRODUCE_PRODUCT,
            ReasonCode.PRODUCT_HELP,
        ),
        (
            _classification(
                SemanticIntent.UNRELATED,
                subject=None,
                relation=TopicRelation.NO_ACTIVE_TOPIC,
            ),
            _context(active_topic=False),
            None,
            RoutingAction.INTRODUCE_PRODUCT,
            ReasonCode.UNRELATED_GUIDANCE,
        ),
        (
            _classification(
                SemanticIntent.PITFALL_RESEARCH,
                subject=None,
                relation=TopicRelation.NO_ACTIVE_TOPIC,
                explicit=True,
            ),
            _context(active_topic=False),
            None,
            RoutingAction.CLARIFY,
            ReasonCode.RESEARCH_SUBJECT_REQUIRED,
        ),
        (
            _classification(
                SemanticIntent.PITFALL_RESEARCH,
                subject="租房合同押金",
                relation=TopicRelation.NO_ACTIVE_TOPIC,
                explicit=True,
            ),
            _context(active_topic=False),
            None,
            RoutingAction.RUN_RESEARCH,
            ReasonCode.RESEARCH_AUTHORIZED,
        ),
        (
            _classification(SemanticIntent.CONTEXTUAL_FOLLOW_UP, subject="押金"),
            _context(),
            _memory(MemoryState.SUFFICIENT),
            RoutingAction.ANSWER_FROM_MEMORY,
            ReasonCode.FOLLOW_UP_MEMORY_SUFFICIENT,
        ),
        (
            _classification(SemanticIntent.CONTEXTUAL_FOLLOW_UP, subject="押金"),
            _context(),
            _memory(MemoryState.INSUFFICIENT),
            RoutingAction.OFFER_RESEARCH,
            ReasonCode.FOLLOW_UP_MEMORY_INSUFFICIENT,
        ),
        (
            _classification(
                SemanticIntent.EVIDENCE_EXPANSION,
                subject="更多平台的押金纠纷",
                explicit=True,
            ),
            _context(),
            _memory(MemoryState.INSUFFICIENT),
            RoutingAction.RUN_RESEARCH,
            ReasonCode.EXPANSION_AUTHORIZED,
        ),
        (
            _classification(
                SemanticIntent.EVIDENCE_EXPANSION,
                subject=None,
                explicit=True,
            ),
            _context(reply_correlation_valid=False),
            None,
            RoutingAction.OFFER_RESEARCH,
            ReasonCode.EXPANSION_CORRELATION_REQUIRED,
        ),
        (
            _classification(
                SemanticIntent.PITFALL_RESEARCH,
                subject="装修合同",
                relation=TopicRelation.NEW_SUBJECT,
                explicit=True,
            ),
            _context(),
            None,
            RoutingAction.START_NEW_SESSION,
            ReasonCode.NEW_SUBJECT_SCOPE_TRANSITION,
        ),
        (
            _classification(
                SemanticIntent.PITFALL_RESEARCH,
                subject=None,
                relation=TopicRelation.NEW_SUBJECT,
                explicit=True,
            ),
            _context(),
            None,
            RoutingAction.CLARIFY,
            ReasonCode.RESEARCH_SUBJECT_REQUIRED,
        ),
    ],
)
def test_policy_business_matrix(
    classification: TurnClassification,
    context: ResolvedContext,
    memory: MemoryAssessment | None,
    expected_action: RoutingAction,
    expected_reason: ReasonCode,
) -> None:
    decision = _decide(classification, context=context, memory=memory)

    assert decision.action is expected_action
    assert decision.reason_code is expected_reason


@pytest.mark.parametrize("memory_state", [MemoryState.INSUFFICIENT, MemoryState.UNKNOWN])
def test_contextual_follow_up_with_weak_memory_never_authorizes_research(
    memory_state: MemoryState,
) -> None:
    decision = _decide(
        _classification(
            SemanticIntent.CONTEXTUAL_FOLLOW_UP,
            explicit=True,
        ),
        memory=_memory(memory_state),
    )

    assert decision.action is RoutingAction.OFFER_RESEARCH
    assert decision.action is not RoutingAction.RUN_RESEARCH


@pytest.mark.parametrize(
    "classification",
    [
        _classification(
            SemanticIntent.PITFALL_RESEARCH,
            confidence=0.2,
            explicit=True,
        ),
        _classification(
            SemanticIntent.PITFALL_RESEARCH,
            relation=TopicRelation.AMBIGUOUS,
            explicit=True,
        ),
        _classification(
            SemanticIntent.PITFALL_RESEARCH,
            subject=None,
            explicit=True,
        ),
    ],
)
def test_research_authorization_fails_closed(classification: TurnClassification) -> None:
    decision = _decide(classification)

    assert decision.action is not RoutingAction.RUN_RESEARCH


def test_correlated_expansion_can_resolve_subject_from_validated_context() -> None:
    decision = _decide(
        _classification(
            SemanticIntent.EVIDENCE_EXPANSION,
            subject=None,
            explicit=True,
        ),
        context=_context(reply_correlation_valid=True),
    )

    assert decision.action is RoutingAction.RUN_RESEARCH
    assert decision.selected_subject == "租房押金"


def test_policy_decision_is_deterministic() -> None:
    policy_input = PolicyInput(
        classification=_classification(
            SemanticIntent.PITFALL_RESEARCH,
            explicit=True,
        ),
        context=_context(),
    )

    first = RoutingPolicy().decide(policy_input)
    second = RoutingPolicy().decide(policy_input)

    assert first == second
    assert first.decision_id == second.decision_id


def test_policy_module_has_no_side_effectful_imports() -> None:
    import greenflags.routing.policy as policy_module

    tree = ast.parse(inspect.getsource(policy_module))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    imported.update(
        node.module or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    )
    forbidden_fragments = ("crawler", "auth", "rag", "qdrant", "graph", "frontend", "mcp")

    assert not any(fragment in module for module in imported for fragment in forbidden_fragments)
