"""Application-level typed turn dispatch, independent of SSE transport."""

from __future__ import annotations

from dataclasses import dataclass

from greenflags.routing.memory import TopicMemoryService
from greenflags.routing.models import (
    MemoryAssessment,
    PolicyInput,
    ResolvedContext,
    RouteDecision,
    RoutingAction,
    SemanticIntent,
    TurnClassification,
)
from greenflags.routing.policy import RoutingPolicy
from greenflags.routing.supervisor import TurnSupervisor


@dataclass(frozen=True)
class TurnDispatch:
    """Typed result consumed by transport or a research entry boundary."""

    classification: TurnClassification
    decision: RouteDecision
    reply: str | None
    memory_assessment: MemoryAssessment | None = None


class ChatTurnDispatcher:
    """Run semantic classification and pure policy before side effects."""

    def __init__(
        self,
        *,
        supervisor: TurnSupervisor,
        policy: RoutingPolicy | None = None,
    ) -> None:
        self.supervisor = supervisor
        self.policy = policy or RoutingPolicy()

    async def dispatch(
        self,
        *,
        query: str,
        session_id: str,
        context: ResolvedContext | None = None,
        memory_service: TopicMemoryService | None = None,
    ) -> TurnDispatch:
        # G004 intentionally uses a pre-topic context. Durable topic ownership,
        # memory assessment, and subject transitions belong to G006/G008.
        context = context or ResolvedContext(session_id=session_id)
        classification = await self.supervisor.classify(query, context)
        memory_assessment = None
        if classification.semantic_intent in {
            SemanticIntent.CONTEXTUAL_FOLLOW_UP,
            SemanticIntent.REPORT_QA,
        } and memory_service is not None:
            memory_assessment = await memory_service.assess(context)
        return self._decide(classification, context, memory_assessment)

    async def dispatch_clarification_reply(
        self,
        *,
        query: str,
        session_id: str,
    ) -> TurnDispatch:
        context = ResolvedContext(session_id=session_id)
        classification = await self.supervisor.classify_clarification_reply(query, context)
        return self._decide(classification, context)

    async def dispatch_research_offer_reply(
        self,
        *,
        query: str,
        context: ResolvedContext,
    ) -> TurnDispatch:
        correlated_context = context.model_copy(update={"reply_correlation_valid": True})
        classification = await self.supervisor.classify(query, correlated_context)
        return self._decide(classification, correlated_context)

    def dispatch_invalid_clarification_reply(self, *, session_id: str) -> TurnDispatch:
        context = ResolvedContext(session_id=session_id)
        classification = TurnClassification(
            semantic_intent="pitfall_research",
            confidence=1.0,
            candidate_subject=None,
            topic_relation_hint="no_active_topic",
            explicit_research_request=False,
            classifier_version="invalid-clarification-correlation-v1",
            diagnostics=("invalid_clarification_correlation",),
        )
        return self._decide(classification, context)

    def _decide(
        self,
        classification: TurnClassification,
        context: ResolvedContext,
        memory_assessment: MemoryAssessment | None = None,
    ) -> TurnDispatch:
        decision = self.policy.decide(
            PolicyInput(
                classification=classification,
                context=context,
                memory_assessment=memory_assessment,
            )
        )
        return TurnDispatch(
            classification=classification,
            decision=decision,
            reply=_reply_for(decision.action, context),
            memory_assessment=memory_assessment,
        )


def _reply_for(action: RoutingAction, context: ResolvedContext) -> str | None:
    if action is RoutingAction.RUN_RESEARCH:
        return None
    if action is RoutingAction.CLARIFY:
        return (
            "我可以帮你做避雷研究，但需要先明确具体对象。"
            "请告诉我产品、服务或场景，例如：『租房合同避坑，重点看押金』。"
        )
    if action is RoutingAction.OFFER_RESEARCH:
        return "现有信息不足。你可以明确要求补充平台证据，我再开始新的避雷研究。"
    if action is RoutingAction.ANSWER_FROM_MEMORY:
        return (
            "这是基于当前主题已有报告和证据的回答，本轮不会启动新的抓取。\n\n"
            f"{context.active_topic_summary}"
        )
    if action is RoutingAction.START_NEW_SESSION:
        return "这是一个新的避雷对象，需要先建立独立研究范围；本轮不会直接抓取。"
    return (
        "我是 Green Flags（绿旗助手），专门帮助你从真实用户经验中整理避雷、避坑信息。\n\n"
        "告诉我一个具体对象和你关心的风险点，例如："
        "『租房合同避坑，重点看押金和退租纠纷』。"
    )
