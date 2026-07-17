"""In-process lifecycle control for active streamed chat runs."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass


@dataclass(frozen=True)
class ActiveRun:
    run_id: str
    session_id: str
    task: asyncio.Task[object]


_active_runs: dict[str, ActiveRun] = {}


def register_run(*, run_id: str, session_id: str) -> None:
    """Register the current response task as the owner of ``run_id``."""

    task = asyncio.current_task()
    if task is None:  # pragma: no cover - only possible outside an event loop
        return
    _active_runs[run_id] = ActiveRun(run_id=run_id, session_id=session_id, task=task)


def unregister_run(run_id: str) -> None:
    """Forget a finished run without disturbing a newer task with the same id."""

    active = _active_runs.get(run_id)
    if active is None or active.task is asyncio.current_task():
        _active_runs.pop(run_id, None)


def pause_run(run_id: str) -> ActiveRun | None:
    """Request cooperative cancellation of an active run."""

    active = _active_runs.get(run_id)
    if active is None or active.task.done():
        _active_runs.pop(run_id, None)
        return None
    active.task.cancel("paused by user")
    return active


def session_has_active_run(session_id: str) -> bool:
    """Return whether a session currently owns a live streamed task."""

    return any(
        active.session_id == session_id and not active.task.done()
        for active in _active_runs.values()
    )
