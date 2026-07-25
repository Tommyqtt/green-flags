"""
POST /api/chat — SSE streaming chat endpoint.

Request body → LangGraph pipeline → streams TraceEvents SSE. Each turn is also
saved to the local research workspace so follow-up questions can reuse prior
topic evidence and reports.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import structlog
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
)

from greenflags.agents.chat_controller import (
    build_conversation_memory,
    build_research_contract,
)
from greenflags.agents.graph import build_graph, graph_invoke_config
from greenflags.api.run_control import pause_run, register_run, unregister_run
from greenflags.api.trace import TraceStream, emit_graph_trace_events
from greenflags.auth import auth_required, check_platform_readiness, read_effective_platform_cookie
from greenflags.auth_errors import AuthRejectedError
from greenflags.config import get_settings
from greenflags.reporting import report_payload_with_markdown, write_report_audit_files
from greenflags.routing.application import ChatTurnDispatcher
from greenflags.routing.correlations import (
    ClarificationService,
    ConsumeOutcome,
    CorrelationKind,
    build_clarification_service,
)
from greenflags.routing.memory import TopicMemoryService, build_topic_memory_service
from greenflags.routing.models import RoutingAction, SemanticIntent
from greenflags.routing.research_entry import build_research_entry_components
from greenflags.routing.scope_transitions import (
    ScopeTransitionService,
    TransitionStatus,
    build_scope_transition_service,
)
from greenflags.routing.supervisor import build_default_supervisor
from greenflags.routing.turn_envelopes import TurnDefaults, TurnEnvelopeRepository
from greenflags.schemas import ApprovalDecision, ChatTurnIntent, TraceEventType
from greenflags.storage.rag_index import (
    format_retrieved_context,
    index_evidence_chunks,
    index_plan_chunk,
    index_report_chunks,
    retrieve_relevant_context,
)
from greenflags.storage.redis_client import close_redis, get_cached_report, set_cached_report
from greenflags.storage.research_workspace import ResearchWorkspaceStore

logger = structlog.get_logger(__name__)
router = APIRouter()
settings = get_settings()
turn_dispatcher = ChatTurnDispatcher(supervisor=build_default_supervisor())
clarification_service_factory = build_clarification_service
topic_memory_service_factory = build_topic_memory_service
scope_transition_service_factory = build_scope_transition_service
research_entry_components_factory = build_research_entry_components


def _build_turn_envelope_repository() -> TurnEnvelopeRepository:
    return TurnEnvelopeRepository(ResearchWorkspaceStore())


turn_envelope_repository_factory = _build_turn_envelope_repository


async def _readiness_preflight(
    *,
    workspace: ResearchWorkspaceStore,
    platforms: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return QR-blocking and ambiguous readiness outcomes without opening QR for busy."""

    effective_cookies = {
        platform: read_effective_platform_cookie(platform) for platform in platforms
    }
    results = await check_platform_readiness(
        platforms,
        workspace=workspace,
        effective_cookies=effective_cookies,
        force_active_preflight=settings.chat_auth_active_preflight,
    )
    return auth_required(results), [
        result
        for result in results
        if result.get("decision") == "block_ambiguous"
    ]


async def _claim_auth_recovery_attempt(
    workspace: ResearchWorkspaceStore,
    *,
    session_id: str,
    topic_id: str,
    canonical_original_prompt: str,
) -> bool:
    """Claim the workspace-authoritative retry slot."""

    result = workspace.claim_auth_recovery_attempt(
        session_id=session_id,
        topic_id=topic_id,
        canonical_original_prompt=canonical_original_prompt,
    )
    return (await result).allowed


class ChatApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_id: StrictStr
    decision: ApprovalDecision

    @field_validator("approval_id")
    @classmethod
    def require_approval_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("approval_id must be nonblank")
        return value.strip()


class ChatOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platforms: list[StrictStr] | None = None
    max_iterations: StrictInt | None = Field(default=None, ge=1, le=5)
    deep_mode: StrictBool | None = None
    topic_id: StrictStr | None = None
    auth_recovery: StrictBool = False
    approval: ChatApproval | None = None

    @field_validator("platforms")
    @classmethod
    def validate_platforms(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized = [platform.strip().lower() for platform in value if platform.strip()]
        invalid = set(normalized) - {"xhs", "zhihu", "tieba", "weibo"}
        if invalid:
            raise ValueError(f"unsupported platforms: {sorted(invalid)}")
        return normalized

    @field_validator("topic_id")
    @classmethod
    def normalize_topic_id(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_turn_id: StrictStr
    session_id: StrictStr
    reply_to_correlation_id: StrictStr | None = None
    query: StrictStr
    options: ChatOptions = Field(default_factory=ChatOptions)

    @field_validator("source_turn_id", "session_id")
    @classmethod
    def require_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("turn identity must be nonblank")
        return value.strip()

    @field_validator("reply_to_correlation_id")
    @classmethod
    def normalize_correlation_id(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    @field_validator("query")
    @classmethod
    def require_query(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query must be nonblank")
        return value


async def _stream_graph(request: ChatRequest) -> AsyncGenerator[str, None]:
    """Run LangGraph pipeline and yield SSE-formatted events."""

    envelope_repository = turn_envelope_repository_factory()
    envelope_claim = await envelope_repository.claim(
        request.model_dump(mode="json", exclude_unset=True),
        defaults=TurnDefaults(
            platforms=tuple(settings.default_platform_list),
            max_iterations=settings.max_iterations,
            deep_mode=False,
        ),
    )
    canonical = envelope_claim.envelope.canonical_payload
    session_id = str(canonical["origin_session_id"])
    origin_session_id = session_id
    research_topic_id = canonical["origin_topic_id"]
    source_turn_id = request.source_turn_id
    query = str(canonical["query"])
    platform_list = list(canonical["platforms"])
    max_iterations = int(canonical["max_iterations"])
    effective_deep_mode = bool(canonical["deep_mode"])
    canonical_approval = canonical["approval"]
    if canonical_approval is not None:
        effective_deep_mode = effective_deep_mode or (
            canonical_approval["decision"] == ApprovalDecision.APPROVED.value
        )
    if envelope_claim.replayed and envelope_claim.terminal_events:
        for encoded in envelope_claim.terminal_events:
            yield encoded
        yield "data: [DONE]\n\n"
        return
    trace_stream = TraceStream(
        origin_session_id=origin_session_id,
        source_turn_id=source_turn_id,
    )
    emitted_events: list[str] = []

    def sse(*args: Any, **kwargs: Any) -> str:
        encoded = trace_stream.emit(*args, **kwargs)
        if encoded is None:
            raise RuntimeError("duplicate trace event escaped the stream adapter")
        emitted_events.append(encoded)
        return encoded

    async def finalize_stream(status: str = "completed") -> str:
        await envelope_repository.complete(
            envelope_claim.envelope,
            status=status,
            events=emitted_events,
        )
        return "data: [DONE]\n\n"

    yield sse(
        "turn_ack",
        {
            "source_turn_id": source_turn_id,
            "session_id": session_id,
        },
    )
    if envelope_claim.conflict:
        yield sse(
            "turn_conflict",
            {
                "origin_session_id": origin_session_id,
                "source_turn_id": source_turn_id,
                "fingerprint": envelope_claim.envelope.fingerprint,
            },
        )
        yield sse(
            TraceEventType.CHAT_REPLY.value,
            {"message": "同一个请求标识已绑定到不同内容，本轮不会继续处理。"},
        )
        yield "data: [DONE]\n\n"
        return
    if envelope_claim.replayed:
        yield sse(
            "turn_replay",
            {
                "origin_session_id": origin_session_id,
                "source_turn_id": source_turn_id,
                "fingerprint": envelope_claim.envelope.fingerprint,
            },
        )
        yield sse(
            TraceEventType.CHAT_REPLY.value,
            {"message": "这条请求已处理过；为避免重复检索，本轮不会再次执行。"},
        )
        yield "data: [DONE]\n\n"
        return

    clarification_service: ClarificationService | None = None
    consumed_correlation_id: str | None = None
    consumed_correlation_status: str | None = None
    decision_phase = "initial"
    topic_memory_service: TopicMemoryService | None = None
    resolved_context = None
    topic_resolution_invalid = False
    if research_topic_id:
        topic_memory_service = topic_memory_service_factory()
        topic_resolution = await topic_memory_service.resolve(
            session_id=session_id,
            topic_id=research_topic_id,
        )
        resolved_context = topic_resolution.context
        topic_resolution_invalid = resolved_context is None

    reply_to_correlation_id = canonical["reply_to_correlation_id"]
    if reply_to_correlation_id:
        clarification_service = clarification_service_factory()
        consume_result = await clarification_service.consume(
            reply_to_correlation_id,
            session_id=session_id,
            topic_id=research_topic_id,
        )
        yield sse(
            "correlation_status",
            consume_result.sse_payload(reply_to_correlation_id),
        )
        if consume_result.outcome is ConsumeOutcome.CONSUMED:
            consumed_correlation_id = reply_to_correlation_id
            consumed_correlation_status = consume_result.outcome.value
            consumed = consume_result.correlation
            if (
                consumed is not None
                and consumed.kind is CorrelationKind.RESEARCH_OFFER
                and resolved_context is not None
            ):
                dispatch = await turn_dispatcher.dispatch_research_offer_reply(
                    query=query,
                    context=resolved_context,
                )
            else:
                dispatch = await turn_dispatcher.dispatch_clarification_reply(
                    query=query,
                    session_id=session_id,
                )
        else:
            if resolved_context is not None:
                dispatch = await turn_dispatcher.dispatch(
                    query=query,
                    session_id=session_id,
                    context=resolved_context,
                    memory_service=topic_memory_service,
                )
            else:
                dispatch = turn_dispatcher.dispatch_invalid_clarification_reply(
                    session_id=session_id
                )
    elif topic_resolution_invalid:
        dispatch = turn_dispatcher.dispatch_invalid_clarification_reply(session_id=session_id)
    else:
        dispatch = await turn_dispatcher.dispatch(
            query=query,
            session_id=session_id,
            context=resolved_context,
            memory_service=topic_memory_service,
        )
    classification = dispatch.classification
    decision = dispatch.decision
    yield sse(
        TraceEventType.TURN_CLASSIFIED.value,
        {
            "intent": classification.semantic_intent.value,
            "confidence": classification.confidence,
            "candidate_subject": classification.candidate_subject,
            "topic_relation": classification.topic_relation_hint.value,
            "explicit_research_request": classification.explicit_research_request,
            "classifier_version": classification.classifier_version,
            "diagnostics": list(classification.diagnostics),
        },
    )
    initial_decision_payload = decision.model_dump(mode="json")
    initial_decision_payload.update(
        {
            "decision_phase": "initial",
            "origin_session_id": origin_session_id,
            "source_turn_id": source_turn_id,
        }
    )
    trace_stream.bind_decision(decision.decision_id, phase="initial")
    yield sse("route_decision", initial_decision_payload)

    if decision.action is RoutingAction.START_NEW_SESSION:
        scope_service: ScopeTransitionService = scope_transition_service_factory()
        execution = await scope_service.execute(
            origin_session_id=origin_session_id,
            source_turn_id=source_turn_id,
            query=query,
            subject=decision.selected_subject or query,
            old_topic_id=research_topic_id,
            initial_decision_id=decision.decision_id,
        )
        transition = execution.transition
        if execution.conflict:
            yield sse(
                "turn_conflict",
                {
                    "origin_session_id": origin_session_id,
                    "source_turn_id": source_turn_id,
                    "transition_id": transition.transition_id,
                },
            )
            yield sse(
                TraceEventType.CHAT_REPLY.value,
                {"message": "同一个请求标识对应了不同的新主题，本轮不会启动研究。"},
            )
            yield await finalize_stream("conflict")
            return
        yield sse(
            "start_new_session",
            {
                "new_session_id": transition.new_session_id,
                "new_topic_id": transition.new_topic_id,
                "origin_session_id": origin_session_id,
                "transition_id": transition.transition_id,
            },
        )
        if transition.second_decision_data is not None:
            trace_stream.bind_decision(
                str(transition.second_decision_data["decision_id"]),
                phase="post_scope",
            )
            yield sse("route_decision", transition.second_decision_data)
        if (
            execution.replayed
            or transition.status is TransitionStatus.FAILED
            or not execution.should_execute_second_action
        ):
            yield sse(
                TraceEventType.CHAT_REPLY.value,
                {"message": "新的避雷主题范围已建立；已复用之前的处理结果。"},
            )
            yield await finalize_stream()
            return
        post_scope_decision = execution.second_decision
        if post_scope_decision is None:
            yield sse(
                TraceEventType.CHAT_REPLY.value,
                {"message": "新主题已建立，但二次路由不可用，本轮不会启动研究。"},
            )
            yield await finalize_stream("failed")
            return
        decision = post_scope_decision
        decision_phase = "post_scope"
        session_id = transition.new_session_id
        research_topic_id = transition.new_topic_id

    if decision.action is not RoutingAction.RUN_RESEARCH:
        assistant_message = dispatch.reply or decision.user_message

        async def persist_control_exchange() -> None:
            await envelope_repository.workspace.record_control_exchange(
                session_id=origin_session_id,
                source_turn_id=source_turn_id,
                user_content=query,
                assistant_content=assistant_message,
            )

        if decision.action is RoutingAction.CLARIFY:
            if clarification_service is None:
                clarification_service = clarification_service_factory()
            clarification = await clarification_service.open_clarification(
                session_id=session_id,
                source_turn_id=source_turn_id,
                question=assistant_message,
            )
            yield sse("clarification_required", clarification.sse_payload())
        elif decision.action is RoutingAction.OFFER_RESEARCH:
            if clarification_service is None:
                clarification_service = clarification_service_factory()
            if research_topic_id is None:
                await persist_control_exchange()
                yield sse(
                    TraceEventType.CHAT_REPLY.value,
                    {"message": assistant_message},
                )
                yield await finalize_stream()
                return
            offer = await clarification_service.open_research_offer(
                session_id=origin_session_id,
                topic_id=research_topic_id,
                source_turn_id=source_turn_id,
                question=assistant_message,
            )
            yield sse("research_offer", offer.sse_payload())
        if (
            research_topic_id is None
            or classification.semantic_intent is SemanticIntent.PRODUCT_HELP
        ):
            await persist_control_exchange()
        yield sse(
            TraceEventType.CHAT_REPLY.value,
            {"message": assistant_message},
        )
        yield await finalize_stream()
        return

    concrete_subject = decision.selected_subject
    if concrete_subject is None:
        yield sse(
            TraceEventType.RECOVERY.value,
            {
                "kind": "research_authorization",
                "status": "rejected",
                "reason": "concrete_subject_required",
                "retryable": False,
            },
        )
        yield sse(
            TraceEventType.CHAT_REPLY.value,
            {"message": "请先明确需要避雷的具体对象，本轮不会启动检索。"},
        )
        yield await finalize_stream()
        return

    workspace = ResearchWorkspaceStore()
    topic = await workspace.ensure_topic(
        session_id=session_id,
        query=query,
        topic_id=research_topic_id,
    )
    await workspace.record_message(
        session_id=session_id,
        topic_id=topic.id,
        role="user",
        content=query,
    )
    workspace_context = await workspace.build_context(
        session_id=session_id,
        topic_id=topic.id,
    )
    (
        research_repository,
        chat_grant_factory,
        _explicit_grant_factory,
        research_facade,
    ) = research_entry_components_factory()
    await research_repository.persist_route_decision(
        decision=decision,
        origin_session_id=origin_session_id,
        source_turn_id=source_turn_id,
        decision_phase=decision_phase,
        selected_session_id=session_id,
        selected_topic_id=topic.id,
        concrete_subject=concrete_subject,
        correlation_id=consumed_correlation_id,
        correlation_status=consumed_correlation_status,
    )
    chat_grant = await chat_grant_factory.issue(
        decision_id=decision.decision_id,
        decision_phase=decision_phase,
        origin_session_id=origin_session_id,
        source_turn_id=source_turn_id,
        selected_session_id=session_id,
        selected_topic_id=topic.id,
        concrete_subject=concrete_subject,
        router_version=decision.router_version,
        correlation_id=consumed_correlation_id,
    )
    research_command = await research_facade.prepare_chat(chat_grant)
    trace_stream.bind_run(research_command.run_id)
    turn_intent = (
        ChatTurnIntent.EVIDENCE_EXPANSION
        if classification.semantic_intent is SemanticIntent.EVIDENCE_EXPANSION
        else ChatTurnIntent.NEW_RESEARCH_TOPIC
    )
    research_contract = build_research_contract(
        query=query,
        intent=turn_intent,
        platforms=platform_list,
        deep_mode=effective_deep_mode,
        max_iterations=max_iterations,
        memory=workspace_context,
    )
    retrieved_evidence = []
    retrieved_reports = []
    retrieved_plans = []
    retrieved_context_text = ""
    combined_evidence_context = workspace_context.summary

    def _payload_with_audit(payload: dict[str, Any], *, cache_hit: bool) -> dict[str, Any]:
        try:
            return write_report_audit_files(
                payload,
                query=query,
                platforms=platform_list,
                session_id=session_id,
                cache_hit=cache_hit,
            )
        except Exception as exc:  # pragma: no cover - audit failures should not break chat
            logger.warning("report_audit_write_failed", error=str(exc), session_id=session_id)
            return payload

    def _eval_payload(report_payload: dict[str, Any] | None) -> dict[str, Any]:
        sections = report_payload.get("sections", []) if report_payload else []
        if not isinstance(sections, list):
            sections = []
        cited_sections = 0
        for section in sections:
            if not isinstance(section, dict):
                continue
            citations = section.get("citations") or []
            web_citations = section.get("web_citations") or []
            if citations or web_citations:
                cited_sections += 1
        coverage = cited_sections / len(sections) if sections else 0.0
        return {
            "citation_coverage": coverage,
            "section_count": len(sections),
            "retrieved_context_count": len(retrieved_evidence),
            "prior_evidence_count": workspace_context.evidence_count,
        }

    async def _complete_workspace_run(
        *,
        run_id: str,
        payload: dict[str, Any],
        cache_hit: bool,
        final_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        final_state = final_state or {}
        await workspace.save_plan(run_id=run_id, plan=final_state.get("current_plan"))
        evidence_count = await workspace.save_corpus(
            session_id=session_id,
            topic_id=topic.id,
            run_id=run_id,
            raw_corpus=final_state.get("raw_corpus"),
            filtered_corpus=final_state.get("filtered_corpus"),
            web_corpus=final_state.get("web_corpus"),
        )
        indexed_count = await index_evidence_chunks(
            await workspace.list_evidence_chunks(
                session_id=session_id,
                topic_id=topic.id,
                run_id=run_id,
            )
        )
        indexed_plan_count = await index_plan_chunk(
            final_state.get("current_plan"),
            topic_id=topic.id,
            run_id=run_id,
        )
        indexed_report_count = await index_report_chunks(
            final_state.get("report"),
            topic_id=topic.id,
            run_id=run_id,
        )
        audited_payload = _payload_with_audit(payload, cache_hit=cache_hit)
        audited_payload["workspace"] = {
            "session_id": session_id,
            "topic_id": topic.id,
            "run_id": run_id,
            "evidence_saved": evidence_count,
            "rag_indexed": indexed_count,
            "rag_plans_indexed": indexed_plan_count,
            "rag_reports_indexed": indexed_report_count,
            "prior_evidence_count": workspace_context.evidence_count,
            "prior_report_count": workspace_context.report_count,
        }
        await workspace.complete_run(
            run_id=run_id,
            report=audited_payload,
            audit=audited_payload.get("audit"),
        )
        await workspace.record_message(
            session_id=session_id,
            topic_id=topic.id,
            role="assistant",
            content=audited_payload.get("markdown") or audited_payload.get("summary") or "",
        )
        return audited_payload

    run_id = await workspace.create_run(
        session_id=session_id,
        topic_id=topic.id,
        query=query,
        platforms=platform_list,
        mode="deep_crawl" if effective_deep_mode else "research_run",
        run_id=research_command.run_id,
    )
    register_run(run_id=run_id, session_id=session_id)

    dispatch_claimed = False
    try:
        yield sse(TraceEventType.GOAL_CONTRACT.value, research_contract.model_dump(mode="json"))
        yield sse(
            TraceEventType.BRANCH_START.value,
            {"name": "rag_memory", "topic_id": topic.id},
        )
        retrieved_evidence, retrieved_reports, retrieved_plans = await retrieve_relevant_context(
            query=query,
            topic_id=topic.id,
        )
        retrieved_context_text = format_retrieved_context(retrieved_evidence)
        combined_evidence_context = "\n".join(
            part for part in (workspace_context.summary, retrieved_context_text) if part
        )
        conversation_memory = build_conversation_memory(
            topic_id=topic.id,
            workspace_context=workspace_context,
            retrieved_evidence=retrieved_evidence,
            retrieved_reports=retrieved_reports,
            retrieved_plans=retrieved_plans,
        )
        yield sse(TraceEventType.MEMORY_USED.value, conversation_memory.model_dump(mode="json"))
        yield sse(
            TraceEventType.RAG_RETRIEVAL.value,
            {
                "topic_results": len(retrieved_evidence),
                "report_results": len(retrieved_reports),
                "plan_results": len(retrieved_plans),
                "same_topic_default": True,
            },
        )
        yield sse(
            TraceEventType.BRANCH_RESULT.value,
            {
                "name": "rag_memory",
                "items": len(retrieved_evidence) + len(retrieved_reports) + len(retrieved_plans),
            },
        )
        if retrieved_evidence:
            yield sse(
                TraceEventType.RAG_CONTEXT_USED.value,
                {
                    "items": [
                        result.model_dump(mode="json")
                        for result in retrieved_evidence[:6]
                    ],
                    "context_chars": len(retrieved_context_text),
                },
            )
        for approval in research_contract.approval_required:
            yield sse(TraceEventType.APPROVAL_REQUIRED.value, approval.model_dump(mode="json"))

        # ── Cache check ───────────────────────────────────────────────────────
        cached = await get_cached_report(
            query=query,
            platforms=platform_list,
            session_id=session_id,
            topic_id=topic.id,
            subject=concrete_subject,
            router_version=decision.router_version,
        )
        if cached:
            claim = await research_facade.claim(research_command)
            if not claim.claimed:
                yield sse(
                    TraceEventType.RECOVERY.value,
                    {
                        "kind": "research_dispatch",
                        "status": claim.dispatch.status.value,
                        "run_id": claim.dispatch.run_id,
                        "retryable": False,
                    },
                )
                yield await finalize_stream("dispatch_rejected")
                return
            dispatch_claimed = True
            yield sse(TraceEventType.CACHE_HIT.value, {"ttl_seconds": 86400})
            cached_payload = report_payload_with_markdown(cached)
            cached_payload = await _complete_workspace_run(
                run_id=run_id,
                payload=cached_payload,
                cache_hit=True,
            )
            await research_facade.mark_completed(research_command)
            dispatch_claimed = False
            yield sse(TraceEventType.EVAL_METRIC.value, _eval_payload(cached_payload))
            yield sse(TraceEventType.FINAL_REPORT.value, cached_payload)
            yield await finalize_stream()
            return

        blocking_auth, ambiguous_auth = await _readiness_preflight(
            workspace=workspace,
            platforms=platform_list,
        )
        if ambiguous_auth:
            yield sse(
                TraceEventType.RECOVERY.value,
                {
                    "kind": "auth_busy",
                    "message": "Platform authentication check is temporarily unavailable.",
                    "platforms": ambiguous_auth,
                    "retryable": True,
                },
            )
            yield await finalize_stream("auth_busy")
            return
        if blocking_auth:
            await workspace.seed_auth_recovery_anchor(
                session_id=session_id,
                topic_id=topic.id,
                canonical_original_prompt=query,
            )
            await workspace.complete_run(run_id=run_id, report=None, status="auth_required")
            yield sse(
                TraceEventType.RECOVERY.value,
                {
                    "kind": "auth",
                    "message": "Platform login required before crawl can continue.",
                    "retryable": True,
                },
            )
            yield sse(
                TraceEventType.AUTH_REQUIRED.value,
                {
                    "platforms": blocking_auth,
                    "login_endpoint_template": "/api/auth/login/{platform}",
                    "retryable": True,
                    "workspace": {
                        "session_id": session_id,
                        "topic_id": topic.id,
                        "run_id": run_id,
                    },
                },
            )
            yield await finalize_stream("auth_required")
            return

        if request.options.auth_recovery:
            anchored = await workspace.resolve_auth_recovery_prompt(
                session_id=session_id,
                topic_id=topic.id,
            )
            recovery_prompt = anchored or query
            if not await _claim_auth_recovery_attempt(
                workspace,
                session_id=session_id,
                topic_id=topic.id,
                canonical_original_prompt=recovery_prompt,
            ):
                await workspace.complete_run(
                    run_id=run_id, report=None, status="auth_retry_exhausted"
                )
                yield sse(
                    TraceEventType.ERROR.value,
                    {
                        "code": "auth_retry_exhausted",
                        "message": "Authentication retry limit reached; submit a new research request.",
                        "retryable": False,
                    },
                )
                yield await finalize_stream("auth_retry_exhausted")
                return

        # ── Full graph run ────────────────────────────────────────────────────
        claim = await research_facade.claim(research_command)
        if not claim.claimed:
            yield sse(
                TraceEventType.RECOVERY.value,
                {
                    "kind": "research_dispatch",
                    "status": claim.dispatch.status.value,
                    "run_id": claim.dispatch.run_id,
                    "retryable": False,
                },
            )
            yield await finalize_stream("dispatch_rejected")
            return
        dispatch_claimed = True
        graph = build_graph(research_command)
        initial_state = {
            "user_query": query,
            "session_id": session_id,
            "topic_id": topic.id,
            "run_id": run_id,
            "requested_platforms": platform_list,
            "evidence_context": combined_evidence_context,
            "turn_intent": turn_intent.value,
            "research_contract": research_contract,
            "conversation_memory": conversation_memory,
            "retrieved_context": retrieved_evidence,
            "retrieval_branches": [
                {"name": "rag_memory", "items": len(retrieved_evidence)},
            ],
            "approval_request": None,
            "recovery_actions": [],
            "evaluation_snapshot": None,
            "deep_mode": effective_deep_mode,
            "iteration": 0,
            "max_iterations": max_iterations,
            "clarification_assessment": None,
            "current_plan": None,
            "plan_history": [],
            "raw_corpus": None,
            "filtered_corpus": None,
            "web_corpus": None,
            "report": None,
            "reflection": None,
            "should_loop": False,
            "trace_events": [],
        }

        config = graph_invoke_config(research_command)
        report_dict: dict[str, Any] | None = None
        final_state: dict[str, Any] = {}

        async for event in graph.astream_events(initial_state, config, version="v2"):
            kind = event["event"]

            if kind == "on_chain_start":
                node = event.get("name", "")
                if node in (
                    "planner",
                    "searcher",
                    "web_searcher",
                    "filter",
                    "embedder",
                    "synthesizer",
                    "reflector",
                ):
                    yield sse(
                        TraceEventType.AGENT_START.value,
                        {"name": node},
                        producer="graph_adapter",
                        node=node,
                        iteration=int(final_state.get("iteration", 0) or 0),
                    )

            if kind == "on_chain_end":
                output = event.get("data", {}).get("output", {})
                if isinstance(output, dict):
                    for key in (
                        "current_plan",
                        "raw_corpus",
                        "filtered_corpus",
                        "web_corpus",
                        "report",
                    ):
                        if output.get(key) is not None:
                            final_state[key] = output[key]

                    graph_events: list[dict[str, Any]] = []
                    for trace_event in output.get("trace_events") or []:
                        if hasattr(trace_event, "model_dump"):
                            te = trace_event.model_dump()
                        else:
                            te = trace_event
                        graph_events.append(te)
                    for encoded in emit_graph_trace_events(
                        trace_stream,
                        node=str(event.get("name") or "graph"),
                        iteration=int(output.get("iteration", 0) or 0),
                        events=graph_events,
                    ):
                        yield encoded

                    if output.get("report") and report_dict is None:
                        report_obj = output["report"]
                        report_dict = report_payload_with_markdown(report_obj)

            if kind == "on_chain_stream":
                chunk = event.get("data", {}).get("chunk", "")
                if chunk:
                    yield sse(
                        TraceEventType.TOKEN.value,
                        {"text": str(chunk)},
                        producer="graph_adapter",
                        node=str(event.get("name") or "graph"),
                        iteration=int(final_state.get("iteration", 0) or 0),
                    )

        if report_dict:
            await set_cached_report(
                query=query,
                platforms=platform_list,
                session_id=session_id,
                topic_id=topic.id,
                subject=concrete_subject,
                router_version=decision.router_version,
                report=report_dict,
            )
        final_payload = await _complete_workspace_run(
            run_id=run_id,
            payload=report_dict,
            cache_hit=False,
            final_state=final_state,
        )
        await research_facade.mark_completed(research_command)
        dispatch_claimed = False
        yield sse(TraceEventType.EVAL_METRIC.value, _eval_payload(final_payload))
        yield sse(TraceEventType.FINAL_REPORT.value, final_payload)

        yield await finalize_stream()

    except asyncio.CancelledError:
        if dispatch_claimed:
            await research_facade.mark_uncertain(research_command, "cancelled")
            dispatch_claimed = False
        message = "本轮检索已暂停。你可以调整检索设置后重新提交。"
        await workspace.complete_run(run_id=run_id, report=None, status="paused")
        await workspace.record_message(
            session_id=session_id,
            topic_id=topic.id,
            role="assistant",
            content=message,
        )
        yield sse(
            TraceEventType.RUN_PAUSED.value,
            {"run_id": run_id, "message": message},
        )
        yield await finalize_stream("paused")
    except AuthRejectedError as exc:
        if dispatch_claimed:
            await research_facade.mark_auth_required(research_command, str(exc))
            dispatch_claimed = False
        await workspace.complete_run(run_id=run_id, report=None, status="auth_required")
        await workspace.seed_auth_recovery_anchor(
            session_id=session_id,
            topic_id=topic.id,
            canonical_original_prompt=query,
        )
        platform = exc.platform
        invalidated_platforms = [platform] if platform else platform_list
        for platform_name in invalidated_platforms:
            try:
                await workspace.invalidate_platform_auth_probes(platform=platform_name)
            except Exception:
                logger.warning(
                    "auth_probe_invalidation_failed",
                    platform=platform_name,
                )
        platforms = [
            {
                "platform": platform,
                "status": "expired",
                "message": str(exc),
            }
        ] if platform else [
            {
                "platform": name,
                "status": "expired",
                "message": str(exc),
            }
            for name in platform_list
        ]
        yield sse(
            TraceEventType.RECOVERY.value,
            {
                "kind": "auth",
                "message": "Platform login required before crawl can continue.",
                "retryable": True,
            },
        )
        yield sse(
            TraceEventType.AUTH_REQUIRED.value,
            {
                "platforms": platforms,
                "login_endpoint_template": "/api/auth/login/{platform}",
                "retryable": True,
                "workspace": {
                    "session_id": session_id,
                    "topic_id": topic.id,
                    "run_id": run_id,
                },
            },
        )
        yield await finalize_stream("auth_required")
    except Exception as exc:
        if dispatch_claimed:
            await research_facade.mark_uncertain(research_command, str(exc))
            dispatch_claimed = False
        logger.error("chat_stream_error", error=str(exc), session_id=session_id)
        await workspace.complete_run(run_id=run_id, report=None, status="failed")
        yield sse(TraceEventType.ERROR.value, {"message": str(exc)})
        yield await finalize_stream("failed")
    finally:
        unregister_run(run_id)
        await close_redis()


@router.post("/chat")
async def chat(request: ChatRequest) -> StreamingResponse:
    """SSE endpoint for Streamlit / future Next.js frontend."""
    return StreamingResponse(
        _stream_graph(request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/chat/runs/{run_id}/pause")
async def pause_chat_run(run_id: str) -> dict[str, str]:
    """Pause an active research stream by cancelling its owning task."""

    active = pause_run(run_id)
    if active is None:
        return {"run_id": run_id, "status": "not_active"}
    return {"run_id": run_id, "status": "pausing"}
