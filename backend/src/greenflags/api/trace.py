"""Deterministic SSE event identity and per-stream sequencing."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any


class TraceStream:
    """Assign stable event IDs while suppressing duplicate producer events."""

    def __init__(self, *, origin_session_id: str, source_turn_id: str) -> None:
        if not origin_session_id.strip() or not source_turn_id.strip():
            raise ValueError("trace stream requires origin session and source turn identity")
        self.origin_session_id = origin_session_id
        self.source_turn_id = source_turn_id
        self.decision_id: str | None = None
        self.decision_phase = "initial"
        self.run_id: str | None = None
        self.sequence = 0
        self.duplicate_count = 0
        self._seen: set[str] = set()
        self._ordinals: defaultdict[tuple[object, ...], int] = defaultdict(int)
        self._graph_history: list[str] = []

    def bind_decision(self, decision_id: str, *, phase: str) -> None:
        if not decision_id.strip() or phase not in {"initial", "post_scope"}:
            raise ValueError("trace decision identity is invalid")
        self.decision_id = decision_id
        self.decision_phase = phase

    def bind_run(self, run_id: str) -> None:
        if not run_id.strip():
            raise ValueError("trace run identity is invalid")
        self.run_id = run_id

    def emit(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        producer: str = "api",
        node: str = "",
        iteration: int = 0,
        local_ordinal: int | None = None,
    ) -> str | None:
        if local_ordinal is None:
            counter_key = (
                self.decision_id,
                self.run_id,
                producer,
                node,
                iteration,
                event_type,
            )
            local_ordinal = self._ordinals[counter_key]
            self._ordinals[counter_key] += 1
        event_id = self._event_id(
            event_type=event_type,
            producer=producer,
            node=node,
            iteration=iteration,
            local_ordinal=local_ordinal,
        )
        if event_id in self._seen:
            self.duplicate_count += 1
            return None
        self._seen.add(event_id)
        self.sequence += 1
        data = json.dumps(
            {
                "event_id": event_id,
                "sequence": self.sequence,
                "decision_id": self.decision_id,
                "run_id": self.run_id,
                "producer": producer,
                "node": node or None,
                "iteration": iteration,
                "timestamp": datetime.now(tz=UTC).isoformat(),
                "type": event_type,
                "payload": payload,
            },
            ensure_ascii=False,
        )
        return f"data: {data}\n\n"

    def _event_id(
        self,
        *,
        event_type: str,
        producer: str,
        node: str,
        iteration: int,
        local_ordinal: int,
    ) -> str:
        if self.decision_id is None:
            identity = (
                f"pre:{self.origin_session_id}:{self.source_turn_id}:"
                f"{event_type}:{local_ordinal}"
            )
        else:
            identity = "\x1f".join(
                (
                    "event-v1",
                    self.decision_id,
                    self.decision_phase,
                    self.run_id or "",
                    producer,
                    node,
                    str(iteration),
                    event_type,
                    str(local_ordinal),
                )
            )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def graph_delta(
        self,
        events: list[dict[str, Any]],
    ) -> list[tuple[int, dict[str, Any]]]:
        """Return only newly appended events from a cumulative graph trace list."""

        fingerprints = [
            json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            for event in events
        ]
        prior = self._graph_history
        if len(fingerprints) >= len(prior) and fingerprints[: len(prior)] == prior:
            start = len(prior)
            self.duplicate_count += start
            self._graph_history = fingerprints
            return list(enumerate(events[start:], start=start))
        if len(fingerprints) <= len(prior) and prior[: len(fingerprints)] == fingerprints:
            self.duplicate_count += len(fingerprints)
            return []

        seen = set(prior)
        delta: list[tuple[int, dict[str, Any]]] = []
        for event, fingerprint in zip(events, fingerprints, strict=True):
            if fingerprint in seen:
                self.duplicate_count += 1
                continue
            ordinal = len(self._graph_history)
            self._graph_history.append(fingerprint)
            seen.add(fingerprint)
            delta.append((ordinal, event))
        return delta


def emit_graph_trace_events(
    stream: TraceStream,
    *,
    node: str,
    iteration: int,
    events: list[dict[str, Any]],
) -> list[str]:
    """Adapt cumulative graph-local events into one deduplicated SSE delta."""

    encoded: list[str] = []
    for local_ordinal, event in stream.graph_delta(events):
        chunk = stream.emit(
            str(event["type"]),
            dict(event.get("payload") or {}),
            producer="graph",
            node=node,
            iteration=iteration,
            local_ordinal=local_ordinal,
        )
        if chunk is not None:
            encoded.append(chunk)
    return encoded
