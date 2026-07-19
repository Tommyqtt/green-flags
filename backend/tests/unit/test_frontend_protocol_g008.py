"""TTD tests for the Streamlit pending-turn protocol state machine."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from frontend.protocol import (
    PendingTurnState,
    apply_stream_event,
    build_request_payload,
    finish_stream,
    new_pending_turn,
    renew_turn_after_auth,
    terminal_report,
)


def test_streamlit_app_is_wired_to_pending_turn_protocol() -> None:
    app_source = (Path(__file__).resolve().parents[3] / "frontend" / "app.py").read_text()
    assert "from frontend.protocol import" in app_source
    assert "new_pending_turn" in app_source
    assert "build_request_payload" in app_source
    assert "apply_stream_event" in app_source
    assert "finish_stream" in app_source
    assert "renew_turn_after_auth" in app_source
    assert "terminal_report" in app_source
    assert '"trace": []' in app_source
    assert 'if report.get("chitchat")' in app_source


def test_retry_reuses_source_turn_id_and_exact_correlation() -> None:
    correlation = {
        "correlation_id": "offer-1",
        "kind": "research_offer",
        "session_id": "session-1",
        "topic_id": "topic-1",
    }
    turn = new_pending_turn(
        query="继续查押金纠纷",
        session_id="session-1",
        topic_id="topic-1",
    )
    first = build_request_payload(turn, platforms=["xhs"], correlation=correlation)
    finish_stream(turn, saw_done=False)
    retry = build_request_payload(turn, platforms=["xhs"], correlation=correlation)

    assert turn["state"] is PendingTurnState.CONNECTING
    assert first["source_turn_id"] == retry["source_turn_id"] == turn["source_turn_id"]
    assert first["reply_to_correlation_id"] == retry["reply_to_correlation_id"] == "offer-1"

    wrong_topic = dict(correlation, topic_id="topic-2")
    payload = build_request_payload(turn, platforms=["xhs"], correlation=wrong_topic)
    assert payload["reply_to_correlation_id"] == ""


def test_event_id_dedupe_and_matching_correlation_clear() -> None:
    turn = new_pending_turn(query="租房避坑", session_id="session-1", topic_id=None)
    first = {
        "event_id": "event-1",
        "sequence": 1,
        "type": "clarification_required",
        "payload": {"correlation_id": "clarify-1", "kind": "clarification"},
    }
    assert apply_stream_event(turn, first)
    assert not apply_stream_event(turn, first)
    assert turn["pending_correlation"]["correlation_id"] == "clarify-1"

    assert apply_stream_event(
        turn,
        {
            "event_id": "event-2",
            "sequence": 2,
            "type": "correlation_status",
            "payload": {"correlation_id": "different", "status": "consumed"},
        },
    )
    assert turn["pending_correlation"]["correlation_id"] == "clarify-1"
    assert apply_stream_event(
        turn,
        {
            "event_id": "event-3",
            "sequence": 3,
            "type": "correlation_status",
            "payload": {"correlation_id": "clarify-1", "status": "consumed"},
        },
    )
    assert turn["pending_correlation"] is None


def test_scope_transition_applies_once_and_conflict_is_terminal() -> None:
    turn = new_pending_turn(query="装修避坑", session_id="old-session", topic_id="old-topic")
    transition = {
        "event_id": "transition-event",
        "sequence": 1,
        "type": "start_new_session",
        "payload": {
            "transition_id": "transition-1",
            "new_session_id": "new-session",
            "new_topic_id": "new-topic",
        },
    }
    assert apply_stream_event(turn, transition)
    assert turn["session_id"] == "new-session"
    assert turn["topic_id"] == "new-topic"
    assert not apply_stream_event(turn, dict(transition, event_id="transition-replay"))

    assert apply_stream_event(
        turn,
        {
            "event_id": "conflict-event",
            "sequence": 2,
            "type": "turn_conflict",
            "payload": {"message": "请求身份冲突"},
        },
    )
    assert turn["state"] is PendingTurnState.CONFLICT_DRAINING
    finish_stream(turn, saw_done=True)
    assert turn["state"] is PendingTurnState.CONFLICT
    assert turn["assistant_error"] == "请求身份冲突"


def test_done_never_overwrites_failed_or_cancelled_terminal_state() -> None:
    failed = new_pending_turn(query="租房避坑", session_id="s", topic_id=None)
    apply_stream_event(
        failed,
        {
            "event_id": "failed",
            "sequence": 1,
            "type": "error",
            "payload": {"message": "backend failed"},
        },
    )
    finish_stream(failed, saw_done=True)
    assert failed["state"] is PendingTurnState.FAILED

    cancelled = new_pending_turn(query="租房避坑", session_id="s", topic_id=None)
    cancelled["state"] = PendingTurnState.CANCELLED
    finish_stream(cancelled, saw_done=True)
    assert cancelled["state"] is PendingTurnState.CANCELLED


def test_auth_completion_renews_turn_identity_without_duplicate_user_echo() -> None:
    turn = new_pending_turn(
        query="租房合同避坑",
        session_id="session-auth",
        topic_id="topic-auth",
        source_turn_id="source-auth-required",
    )
    turn["user_message_recorded"] = True
    turn["seen_event_ids"].add("auth-event")

    renewed = renew_turn_after_auth(turn)
    payload = build_request_payload(renewed, platforms=["xhs"])

    assert renewed["source_turn_id"] != turn["source_turn_id"]
    assert payload["source_turn_id"] == renewed["source_turn_id"]
    assert renewed["state"] is PendingTurnState.CONNECTING
    assert renewed["seen_event_ids"] == set()
    assert renewed["user_message_recorded"] is True
    assert (renewed["query"], renewed["session_id"], renewed["topic_id"]) == (
        turn["query"],
        turn["session_id"],
        turn["topic_id"],
    )


@pytest.mark.parametrize(
    ("event_type", "payload", "expected"),
    [
        (
            "final_report",
            {"markdown": "# 租房避雷报告", "summary": "押金风险"},
            {"markdown": "# 租房避雷报告", "summary": "押金风险"},
        ),
        (
            "chat_reply",
            {"message": "请告诉我一个明确的避雷对象。"},
            {"markdown": "请告诉我一个明确的避雷对象。", "chitchat": True},
        ),
    ],
)
def test_terminal_payload_survives_disconnect_before_done_and_replay_dedupe(
    event_type: str,
    payload: dict,
    expected: dict,
) -> None:
    turn = new_pending_turn(
        query="租房避坑",
        session_id="session-terminal",
        topic_id=None,
        source_turn_id="source-terminal",
    )
    build_request_payload(turn, platforms=["xhs"])
    event = {
        "event_id": "terminal-event",
        "sequence": 1,
        "type": event_type,
        "payload": payload,
    }

    assert apply_stream_event(turn, event)
    assert finish_stream(turn, saw_done=False) is PendingTurnState.DISCONNECTED_RETRYABLE
    assert terminal_report(turn) == expected

    retry = build_request_payload(turn, platforms=["xhs"])
    assert retry["source_turn_id"] == "source-terminal"
    assert not apply_stream_event(turn, event)
    assert terminal_report(turn) == expected
