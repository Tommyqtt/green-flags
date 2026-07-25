"""Pure pending-turn state machine for the Streamlit SSE client."""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Any


class PendingTurnState(StrEnum):
    CREATED = "created"
    CONNECTING = "connecting"
    STREAMING = "streaming"
    DISCONNECTED_RETRYABLE = "disconnected_retryable"
    COMPLETED = "completed"
    CONFLICT_DRAINING = "conflict_draining"
    CONFLICT = "conflict"
    FAILED_DRAINING = "failed_draining"
    FAILED = "failed"
    CANCELLED = "cancelled"


_TERMINAL = {
    PendingTurnState.COMPLETED,
    PendingTurnState.CONFLICT,
    PendingTurnState.FAILED,
    PendingTurnState.CANCELLED,
}
_CLEAR_CORRELATION_STATUSES = {"consumed", "superseded", "expired"}


def new_pending_turn(
    *,
    query: str,
    session_id: str,
    topic_id: str | None,
    source_turn_id: str | None = None,
) -> dict[str, Any]:
    return {
        "query": query,
        "session_id": session_id,
        "topic_id": topic_id,
        "source_turn_id": source_turn_id or str(uuid.uuid4()),
        "state": PendingTurnState.CREATED,
        "seen_event_ids": set(),
        "applied_transition_ids": set(),
        "pending_correlation": None,
        "assistant_error": None,
        "terminal_event": None,
        "user_message_recorded": False,
        "last_sequence": 0,
    }


def renew_turn_after_auth(turn: dict[str, Any]) -> dict[str, Any]:
    """Create a new logical turn after credentials unblock a terminal auth response."""

    renewed = new_pending_turn(
        query=str(turn["query"]),
        session_id=str(turn["session_id"]),
        topic_id=turn.get("topic_id"),
    )
    renewed["user_message_recorded"] = bool(turn.get("user_message_recorded"))
    renewed["auth_recovery"] = True
    return renewed


def terminal_report(turn: dict[str, Any]) -> dict[str, Any] | None:
    """Restore the last user-visible terminal payload across SSE reconnects."""

    event = turn.get("terminal_event") or {}
    event_type = str(event.get("type") or "")
    payload = event.get("payload") or {}
    if event_type == "final_report":
        return dict(payload)
    if event_type == "chat_reply":
        return {"markdown": str(payload.get("message") or ""), "chitchat": True}
    return None


def build_request_payload(
    turn: dict[str, Any],
    *,
    platforms: list[str],
    max_iterations: int = 2,
    deep_mode: bool = False,
    correlation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state = PendingTurnState(turn["state"])
    if state not in {
        PendingTurnState.CREATED,
        PendingTurnState.DISCONNECTED_RETRYABLE,
        PendingTurnState.CONNECTING,
    }:
        raise ValueError(f"turn cannot connect from state {state.value}")
    reply_to = ""
    if (
        correlation is not None
        and correlation.get("session_id") == turn["session_id"]
        and correlation.get("topic_id") == turn.get("topic_id")
    ):
        reply_to = str(correlation.get("correlation_id") or "")
        turn["pending_correlation"] = dict(correlation)
    turn["state"] = PendingTurnState.CONNECTING
    return {
        "source_turn_id": turn["source_turn_id"],
        "session_id": turn["session_id"],
        "reply_to_correlation_id": reply_to,
        "query": turn["query"],
        "options": {
            "platforms": platforms,
            "max_iterations": max_iterations,
            "deep_mode": deep_mode,
            "topic_id": turn.get("topic_id"),
            "auth_recovery": bool(turn.get("auth_recovery")),
        },
    }


def apply_stream_event(turn: dict[str, Any], event: dict[str, Any]) -> bool:
    event_id = str(event.get("event_id") or "")
    if not event_id or event_id in turn["seen_event_ids"]:
        return False
    sequence = int(event.get("sequence") or 0)
    if sequence <= int(turn.get("last_sequence") or 0):
        return False
    turn["seen_event_ids"].add(event_id)
    turn["last_sequence"] = sequence
    if PendingTurnState(turn["state"]) is PendingTurnState.CONNECTING:
        turn["state"] = PendingTurnState.STREAMING

    event_type = str(event.get("type") or "")
    payload = event.get("payload") or {}
    if event_type in {"final_report", "chat_reply"}:
        turn["terminal_event"] = {
            "type": event_type,
            "payload": dict(payload),
        }
    if event_type in {"clarification_required", "research_offer"}:
        correlation_id = str(payload.get("correlation_id") or "")
        if correlation_id:
            turn["pending_correlation"] = {
                "correlation_id": correlation_id,
                "kind": str(payload.get("kind") or event_type),
                "session_id": turn["session_id"],
                "topic_id": turn.get("topic_id"),
            }
    elif event_type == "correlation_status":
        pending = turn.get("pending_correlation")
        if (
            pending
            and pending.get("correlation_id") == payload.get("correlation_id")
            and payload.get("status") in _CLEAR_CORRELATION_STATUSES
        ):
            turn["pending_correlation"] = None
    elif event_type == "start_new_session":
        transition_id = str(payload.get("transition_id") or "")
        if not transition_id or transition_id in turn["applied_transition_ids"]:
            return False
        turn["applied_transition_ids"].add(transition_id)
        turn["session_id"] = str(payload["new_session_id"])
        turn["topic_id"] = str(payload["new_topic_id"])
    elif event_type == "turn_conflict":
        turn["assistant_error"] = str(
            payload.get("message") or "请求身份发生冲突，本轮未启动研究。"
        )
        turn["state"] = PendingTurnState.CONFLICT_DRAINING
    elif event_type == "error":
        turn["assistant_error"] = str(payload.get("message") or "后端处理失败")
        turn["state"] = PendingTurnState.FAILED_DRAINING
    return True


def finish_stream(turn: dict[str, Any], *, saw_done: bool) -> PendingTurnState:
    state = PendingTurnState(turn["state"])
    if state is PendingTurnState.CONFLICT_DRAINING:
        state = PendingTurnState.CONFLICT
    elif state is PendingTurnState.FAILED_DRAINING:
        state = PendingTurnState.FAILED
    elif state in _TERMINAL:
        pass
    elif saw_done:
        state = PendingTurnState.COMPLETED
    else:
        state = PendingTurnState.DISCONNECTED_RETRYABLE
    turn["state"] = state
    return state
