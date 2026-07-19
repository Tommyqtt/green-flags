"""Cross-suite isolation for durable chat control-plane writes."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_chat_turn_control_plane(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Keep envelope/control-topic writes out of the configured workspace."""

    from greenflags.api import chat
    from greenflags.routing.turn_envelopes import TurnEnvelopeRepository
    from greenflags.storage.research_workspace import ResearchWorkspaceStore

    workspace = ResearchWorkspaceStore(tmp_path / "chat-control-plane.sqlite3")
    monkeypatch.setattr(
        chat,
        "turn_envelope_repository_factory",
        lambda: TurnEnvelopeRepository(workspace),
    )
