"""Bounded in-process SSE smoke verification for deterministic fixtures."""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from greenflags.api import chat
from greenflags.api.chat import ChatRequest, _stream_graph
from greenflags.api.health import runtime_diagnostics
from greenflags.routing.turn_envelopes import TurnEnvelopeRepository
from greenflags.storage.research_workspace import ResearchWorkspaceStore


async def _run_fixture(fixture: dict[str, Any]) -> None:
    chunks = [
        chunk
        async for chunk in _stream_graph(ChatRequest.model_validate(fixture["request"]))
    ]
    if not chunks or chunks[-1] != "data: [DONE]\n\n":
        raise AssertionError(f"{fixture['name']}: literal [DONE] sentinel missing")
    events = [
        json.loads(chunk.removeprefix("data: "))
        for chunk in chunks
        if chunk != "data: [DONE]\n\n"
    ]
    event_types = [event["type"] for event in events]
    if event_types != fixture["expected_event_types"]:
        raise AssertionError(
            f"{fixture['name']}: expected {fixture['expected_event_types']}, got {event_types}"
        )
    forbidden = set(fixture.get("forbidden_event_types", []))
    observed_forbidden = forbidden.intersection(event_types)
    if observed_forbidden:
        raise AssertionError(
            f"{fixture['name']}: forbidden research events emitted: {sorted(observed_forbidden)}"
        )
    event_ids = [str(event.get("event_id") or "") for event in events]
    if not all(event_ids) or len(set(event_ids)) != len(event_ids):
        raise AssertionError(f"{fixture['name']}: event IDs are missing or duplicated")
    sequences = [event.get("sequence") for event in events]
    if sequences != list(range(1, len(events) + 1)):
        raise AssertionError(f"{fixture['name']}: invalid stream sequence {sequences}")


async def _run(fixtures: list[dict[str, Any]], timeout: float) -> None:
    health = runtime_diagnostics()
    for field in ("loaded_at", "build_id", "router_version", "workspace"):
        if not health.get(field):
            raise AssertionError(f"runtime diagnostics are missing {field}")
    original_factory = chat.turn_envelope_repository_factory
    with tempfile.TemporaryDirectory(prefix="greenflags-sse-smoke-") as temp_dir:
        workspace = ResearchWorkspaceStore(Path(temp_dir) / "workspace.sqlite3")
        chat.turn_envelope_repository_factory = lambda: TurnEnvelopeRepository(workspace)
        try:
            for fixture in fixtures:
                await asyncio.wait_for(_run_fixture(fixture), timeout=timeout)
        finally:
            chat.turn_envelope_repository_factory = original_factory


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--stubbed", action="store_true")
    parser.add_argument("--timeout", type=float, default=30)
    args = parser.parse_args()
    fixture_files = sorted(args.fixtures.glob("*.json"))
    if not fixture_files:
        raise RuntimeError(f"no SSE fixtures found under {args.fixtures}")
    fixtures = [json.loads(path.read_text()) for path in fixture_files]
    asyncio.run(_run(fixtures, args.timeout))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
