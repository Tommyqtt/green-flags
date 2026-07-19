"""Pure deterministic action policy for Green Flags chat turns."""

from __future__ import annotations

import hashlib
import json

from greenflags.routing.models import (
    CorrelationRequirement,
    MemoryState,
    PolicyInput,
    ReasonCode,
    RouteDecision,
    RoutingAction,
    SemanticIntent,
    TopicRelation,
)

ROUTER_VERSION = "routing-policy-v1"


class RoutingPolicy:
    """Map typed semantic/context evidence to one side-effect-free action."""

    def __init__(self, *, minimum_confidence: float = 0.65) -> None:
        if not 0.0 <= minimum_confidence <= 1.0:
            raise ValueError("minimum_confidence must be between 0 and 1")
        self.minimum_confidence = minimum_confidence

    def decide(self, policy_input: PolicyInput) -> RouteDecision:
        classification = policy_input.classification
        context = policy_input.context
        intent = classification.semantic_intent

        if classification.confidence < self.minimum_confidence:
            action = (
                RoutingAction.INTRODUCE_PRODUCT
                if intent in {SemanticIntent.PRODUCT_HELP, SemanticIntent.UNRELATED}
                or context.active_topic_id is None
                else RoutingAction.CLARIFY
            )
            return self._decision(policy_input, action, ReasonCode.LOW_CONFIDENCE)

        if intent is SemanticIntent.PRODUCT_HELP:
            return self._decision(
                policy_input,
                RoutingAction.INTRODUCE_PRODUCT,
                ReasonCode.PRODUCT_HELP,
            )
        if intent is SemanticIntent.UNRELATED:
            return self._decision(
                policy_input,
                RoutingAction.INTRODUCE_PRODUCT,
                ReasonCode.UNRELATED_GUIDANCE,
            )
        if intent is SemanticIntent.UNKNOWN:
            action = (
                RoutingAction.CLARIFY
                if context.active_topic_id is not None
                else RoutingAction.INTRODUCE_PRODUCT
            )
            return self._decision(policy_input, action, ReasonCode.UNKNOWN_INTENT)

        relation = classification.topic_relation_hint
        if relation is TopicRelation.AMBIGUOUS:
            return self._decision(
                policy_input,
                RoutingAction.CLARIFY,
                ReasonCode.TOPIC_RELATION_AMBIGUOUS,
            )
        if relation is TopicRelation.NO_ACTIVE_TOPIC and context.active_topic_id is not None:
            return self._decision(
                policy_input,
                RoutingAction.CLARIFY,
                ReasonCode.INVALID_CONTEXT,
            )
        if relation is not TopicRelation.NO_ACTIVE_TOPIC and context.active_topic_id is None:
            return self._decision(
                policy_input,
                RoutingAction.CLARIFY,
                ReasonCode.INVALID_CONTEXT,
            )
        if relation is TopicRelation.NEW_SUBJECT and intent in {
            SemanticIntent.PITFALL_RESEARCH,
            SemanticIntent.EVIDENCE_EXPANSION,
        }:
            if classification.candidate_subject is None:
                return self._decision(
                    policy_input,
                    RoutingAction.CLARIFY,
                    ReasonCode.RESEARCH_SUBJECT_REQUIRED,
                    correlation=CorrelationRequirement.CLARIFICATION_REPLY,
                )
            return self._decision(
                policy_input,
                RoutingAction.START_NEW_SESSION,
                ReasonCode.NEW_SUBJECT_SCOPE_TRANSITION,
                subject=classification.candidate_subject,
            )

        if intent is SemanticIntent.PITFALL_RESEARCH:
            return self._pitfall_research(policy_input)
        if intent is SemanticIntent.CONTEXTUAL_FOLLOW_UP:
            return self._contextual_follow_up(policy_input)
        if intent is SemanticIntent.EVIDENCE_EXPANSION:
            return self._evidence_expansion(policy_input)
        if intent is SemanticIntent.REPORT_QA:
            return self._report_qa(policy_input)

        return self._decision(
            policy_input,
            RoutingAction.INTRODUCE_PRODUCT,
            ReasonCode.UNKNOWN_INTENT,
        )

    def _pitfall_research(self, policy_input: PolicyInput) -> RouteDecision:
        classification = policy_input.classification
        subject = classification.candidate_subject
        if subject is None:
            return self._decision(
                policy_input,
                RoutingAction.CLARIFY,
                ReasonCode.RESEARCH_SUBJECT_REQUIRED,
                correlation=CorrelationRequirement.CLARIFICATION_REPLY,
            )
        if not classification.explicit_research_request:
            return self._decision(
                policy_input,
                RoutingAction.CLARIFY,
                ReasonCode.RESEARCH_REQUEST_NOT_EXPLICIT,
                subject=subject,
            )
        return self._decision(
            policy_input,
            RoutingAction.RUN_RESEARCH,
            ReasonCode.RESEARCH_AUTHORIZED,
            subject=subject,
        )

    def _contextual_follow_up(self, policy_input: PolicyInput) -> RouteDecision:
        if policy_input.context.active_topic_id is None:
            return self._decision(
                policy_input,
                RoutingAction.CLARIFY,
                ReasonCode.FOLLOW_UP_TOPIC_REQUIRED,
            )

        assessment = policy_input.memory_assessment
        if assessment is not None and assessment.state is MemoryState.SUFFICIENT:
            return self._decision(
                policy_input,
                RoutingAction.ANSWER_FROM_MEMORY,
                ReasonCode.FOLLOW_UP_MEMORY_SUFFICIENT,
                subject=self._resolved_subject(policy_input),
            )
        if assessment is not None and assessment.state is MemoryState.INSUFFICIENT:
            reason = ReasonCode.FOLLOW_UP_MEMORY_INSUFFICIENT
        else:
            reason = ReasonCode.FOLLOW_UP_MEMORY_UNKNOWN
        return self._decision(
            policy_input,
            RoutingAction.OFFER_RESEARCH,
            reason,
            subject=self._resolved_subject(policy_input),
            correlation=CorrelationRequirement.RESEARCH_OFFER_REPLY,
        )

    def _evidence_expansion(self, policy_input: PolicyInput) -> RouteDecision:
        classification = policy_input.classification
        context = policy_input.context
        candidate_subject = classification.candidate_subject

        if not classification.explicit_research_request:
            return self._decision(
                policy_input,
                RoutingAction.OFFER_RESEARCH,
                ReasonCode.EXPANSION_CORRELATION_REQUIRED,
                subject=self._resolved_subject(policy_input),
                correlation=CorrelationRequirement.RESEARCH_OFFER_REPLY,
            )
        if candidate_subject is not None:
            return self._decision(
                policy_input,
                RoutingAction.RUN_RESEARCH,
                ReasonCode.EXPANSION_AUTHORIZED,
                subject=candidate_subject,
            )
        if context.reply_correlation_valid and context.active_topic_subject:
            return self._decision(
                policy_input,
                RoutingAction.RUN_RESEARCH,
                ReasonCode.EXPANSION_AUTHORIZED,
                subject=context.active_topic_subject,
            )
        return self._decision(
            policy_input,
            RoutingAction.OFFER_RESEARCH,
            ReasonCode.EXPANSION_CORRELATION_REQUIRED,
            subject=context.active_topic_subject,
            correlation=CorrelationRequirement.RESEARCH_OFFER_REPLY,
        )

    def _report_qa(self, policy_input: PolicyInput) -> RouteDecision:
        assessment = policy_input.memory_assessment
        if assessment is not None and assessment.state is MemoryState.SUFFICIENT:
            return self._decision(
                policy_input,
                RoutingAction.ANSWER_FROM_MEMORY,
                ReasonCode.REPORT_MEMORY_SUFFICIENT,
                subject=self._resolved_subject(policy_input),
            )
        return self._decision(
            policy_input,
            RoutingAction.CLARIFY,
            ReasonCode.REPORT_MEMORY_UNAVAILABLE,
            subject=self._resolved_subject(policy_input),
        )

    @staticmethod
    def _resolved_subject(policy_input: PolicyInput) -> str | None:
        return (
            policy_input.classification.candidate_subject
            or policy_input.context.active_topic_subject
        )

    def _decision(
        self,
        policy_input: PolicyInput,
        action: RoutingAction,
        reason: ReasonCode,
        *,
        subject: str | None = None,
        correlation: CorrelationRequirement = CorrelationRequirement.NONE,
    ) -> RouteDecision:
        decision_payload = {
            "router_version": ROUTER_VERSION,
            "minimum_confidence": self.minimum_confidence,
            "input": policy_input.model_dump(mode="json"),
            "action": action.value,
            "reason": reason.value,
            "subject": subject,
            "correlation": correlation.value,
        }
        canonical = json.dumps(
            decision_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        decision_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
        return RouteDecision(
            decision_id=decision_id,
            router_version=ROUTER_VERSION,
            action=action,
            reason_code=reason,
            selected_session_id=policy_input.context.session_id,
            selected_topic_id=policy_input.context.active_topic_id,
            selected_subject=subject,
            correlation_requirement=correlation,
            user_message=self._message_for(action),
        )

    @staticmethod
    def _message_for(action: RoutingAction) -> str:
        return {
            RoutingAction.INTRODUCE_PRODUCT: "介绍 Green Flags，并引导用户提出具体避雷问题。",
            RoutingAction.CLARIFY: "请补充具体避雷对象或范围。",
            RoutingAction.OFFER_RESEARCH: "现有证据不足，询问用户是否需要补充研究。",
            RoutingAction.ANSWER_FROM_MEMORY: "使用当前主题中已选择的证据回答。",
            RoutingAction.START_NEW_SESSION: "新对象需要隔离到新的研究会话。",
            RoutingAction.RUN_RESEARCH: "已满足确定性授权条件，可以进入研究流程。",
        }[action]
