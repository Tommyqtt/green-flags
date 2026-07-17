from __future__ import annotations

import asyncio

import pytest

from greenflags.api.run_control import (
    pause_run,
    register_run,
    session_has_active_run,
    unregister_run,
)


@pytest.mark.asyncio
async def test_registered_run_can_be_paused() -> None:
    started = asyncio.Event()

    async def active_stream() -> None:
        register_run(run_id="run-pause", session_id="session-pause")
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            unregister_run("run-pause")

    task = asyncio.create_task(active_stream())
    await started.wait()

    assert session_has_active_run("session-pause") is True
    assert pause_run("run-pause") is not None
    with pytest.raises(asyncio.CancelledError):
        await task
    assert session_has_active_run("session-pause") is False
    assert pause_run("missing") is None
