"""Application-level typed turn dispatch, independent of SSE transport."""

from __future__ import annotations

from dataclasses import dataclass

from greenflags.routing.models import (
    PolicyInput,
    ResolvedContext,
    RouteDecision,
    RoutingAction,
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

    async def dispatch(self, *, query: str, session_id: str) -> TurnDispatch:
        # G004 intentionally uses a pre-topic context. Durable topic ownership,
        # memory assessment, and subject transitions belong to G006/G008.
        context = ResolvedContext(session_id=session_id)
        classification = await self.supervisor.classify(query, context)
        return self._decide(classification, context)

    async def dispatch_clarification_reply(
        self,
        *,
        query: str,
        session_id: str,
    ) -> TurnDispatch:
        context = ResolvedContext(session_id=session_id)
        classification = await self.supervisor.classify_clarification_reply(query, context)
        return self._decide(classification, context)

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
    ) -> TurnDispatch:
        decision = self.policy.decide(
            PolicyInput(classification=classification, context=context, memory_assessment=None)
        )
        return TurnDispatch(
            classification=classification,
            decision=decision,
            reply=_reply_for(decision.action),
        )


def _reply_for(action: RoutingAction) -> str | None:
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
        return "这个问题应使用当前主题的已有证据回答；本轮不会启动新的抓取。"
    if action is RoutingAction.START_NEW_SESSION:
        return "这是一个新的避雷对象，需要先建立独立研究范围；本轮不会直接抓取。"
    return (
        "我是 Green Flags（绿旗助手），专门帮助你从真实用户经验中整理避雷、避坑信息。\n\n"
        "告诉我一个具体对象和你关心的风险点，例如："
        "『租房合同避坑，重点看押金和退租纠纷』。"
    )
