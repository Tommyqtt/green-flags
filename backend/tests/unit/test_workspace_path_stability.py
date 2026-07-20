"""Workspace path stability after the routing cleanup.

Product-help / zero-research side-effect coverage lives in the G003/G004 suites.
This module keeps the cwd-independent canonical workspace path regression.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from greenflags.config import get_settings
from greenflags.storage.research_workspace import ResearchWorkspaceStore


def test_default_workspace_db_path_is_absolute_and_cwd_independent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repo-root and backend launches must select one canonical workspace DB."""

    repo_root = Path(__file__).resolve().parents[3]
    expected = (
        repo_root / "backend" / "data" / "greenflags-workspace.sqlite3"
    ).resolve()
    monkeypatch.setenv("WORKSPACE_DB_PATH", str(expected))

    get_settings.cache_clear()
    monkeypatch.chdir(repo_root)
    root_launch_path = ResearchWorkspaceStore().db_path
    root_launch_resolved = root_launch_path.resolve()

    get_settings.cache_clear()
    monkeypatch.chdir(repo_root / "backend")
    backend_launch_path = ResearchWorkspaceStore().db_path
    backend_launch_resolved = backend_launch_path.resolve()
    get_settings.cache_clear()

    failures: list[str] = []
    if not root_launch_path.is_absolute():
        failures.append(f"repo-root launch returned relative path: {root_launch_path}")
    if not backend_launch_path.is_absolute():
        failures.append(f"backend launch returned relative path: {backend_launch_path}")
    if root_launch_resolved != backend_launch_resolved:
        failures.append(
            "workspace path drifted with cwd: "
            f"repo-root={root_launch_resolved}, backend={backend_launch_resolved}"
        )
    if root_launch_resolved != expected or backend_launch_resolved != expected:
        failures.append(
            f"both launches must select canonical {expected}; "
            f"got {root_launch_resolved} and {backend_launch_resolved}"
        )

    assert not failures, "\n".join(failures)
