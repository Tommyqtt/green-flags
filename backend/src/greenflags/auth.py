"""Backend-facing authentication lifecycle for MediaCrawler platforms."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from greenflags.auth_readiness import (
    PlatformAuthProbe,
    auth_cookie_fingerprint,
    decide_auth_readiness,
    probe_cache_is_corrupt,
)
from greenflags.config import get_settings
from greenflags.storage.research_workspace import ResearchWorkspaceStore, WorkspaceBusyError
from greenflags.tools.mcp_client import close_mcp_client, get_mcp_client, mcp_client_use_lock

AUTHENTICATED = "authenticated"
AUTH_REQUIRED_STATUSES = frozenset({"missing", "expired"})
_REPO_ROOT = Path(__file__).resolve().parents[3]
_AUTH_SESSION_DIR = _REPO_ROOT / "data" / "auth"

settings = get_settings()


def read_effective_platform_cookie(platform: str) -> str:
    """Match MCP adapter precedence: QR session export, then settings/.env cookie."""

    session_path = _AUTH_SESSION_DIR / f"{platform}_session.cookie"
    try:
        if session_path.is_file() and not session_path.is_symlink():
            exported = session_path.read_text(encoding="utf-8").strip()
            if exported:
                return exported
    except OSError:
        pass
    return str(getattr(settings, f"mediacrawler_{platform}_cookie", "") or "").strip()


def _probe_failure(platform: str, exc: Exception) -> dict[str, Any]:
    return {
        "platform": platform,
        "status": "probe_failed",
        "active": True,
        "credential_source": "none",
        "message": str(exc),
    }


async def check_platform_auth(platforms: list[str], *, active: bool = True) -> list[dict[str, Any]]:
    """Check platforms sequentially because browser profiles cannot share CDP."""
    async with mcp_client_use_lock():
        client = get_mcp_client()
        await client.connect()
        results: list[dict[str, Any]] = []
        try:
            for platform in dict.fromkeys(platforms):
                try:
                    call = client.call_tool("check_auth", {"platform": platform, "active": active})
                    if active:
                        result = await asyncio.wait_for(
                            call,
                            timeout=settings.auth_probe_timeout_seconds,
                        )
                    else:
                        result = await call
                except Exception as exc:
                    result = _probe_failure(platform, exc)
                results.append(result)
            return results
        finally:
            await close_mcp_client()


async def login_platform_qrcode(
    platform: str, *, workspace: ResearchWorkspaceStore | None = None
) -> dict[str, Any]:
    """Run one explicit QR login operation through MCP server."""
    async with mcp_client_use_lock():
        client = get_mcp_client()
        await client.connect()
        try:
            try:
                result = await client.call_tool("login_qrcode", {"platform": platform})
            except Exception as exc:
                return _probe_failure(platform, exc)
            if not isinstance(result, dict):
                return _probe_failure(platform, TypeError("invalid login response"))
            if workspace is not None and result.get("status") == AUTHENTICATED:
                try:
                    await workspace.invalidate_platform_auth_probes(platform=platform)
                except WorkspaceBusyError:
                    result["cache_invalidated"] = False
            return dict(result)
        finally:
            await close_mcp_client()


async def check_platform_readiness(
    platforms: list[str],
    *,
    workspace: ResearchWorkspaceStore,
    effective_cookies: Mapping[str, str | None],
    force_active_preflight: bool | None = None,
) -> list[dict[str, Any]]:
    """Apply cached readiness policy and probe only platforms that need it."""

    active_preflight = (
        settings.chat_auth_active_preflight
        if force_active_preflight is None
        else force_active_preflight
    )
    results: list[dict[str, Any]] = []
    probe_platforms: list[str] = []
    fingerprints: dict[str, str] = {}
    for platform in dict.fromkeys(platforms):
        cookie = effective_cookies.get(platform)
        fingerprint = auth_cookie_fingerprint(cookie)
        fingerprints[platform] = fingerprint
        try:
            cached_probe = await workspace.get_platform_auth_probe(
                platform=platform, fingerprint=fingerprint
            )
            if cached_probe is not None and probe_cache_is_corrupt(cached_probe):
                await workspace.delete_platform_auth_probe(
                    platform=platform, fingerprint=fingerprint
                )
                cached_probe = None
        except WorkspaceBusyError:
            results.append(
                {
                    "platform": platform,
                    "status": "busy",
                    "decision": "block_ambiguous",
                    "retryable": True,
                }
            )
            continue
        decision = decide_auth_readiness(
            platform=platform,
            fingerprint=fingerprint,
            credentials_present=bool(cookie),
            cached_probe=cached_probe,
            force_active_preflight=active_preflight,
            cache_ttl_seconds=settings.auth_probe_cache_ttl_seconds,
        )
        if decision == "allow":
            results.append(
                {
                    "platform": platform,
                    "status": AUTHENTICATED,
                    "decision": decision,
                    "credential_source": cached_probe.credential_source if cached_probe else "none",
                    "cached": True,
                }
            )
        elif decision == "require_login":
            results.append(
                {
                    "platform": platform,
                    "status": "missing" if not cookie else "expired",
                    "decision": decision,
                    "credential_source": cached_probe.credential_source if cached_probe else "none",
                }
            )
        elif decision == "block_ambiguous":
            results.append(
                {
                    "platform": platform,
                    "status": cached_probe.status if cached_probe else "probe_failed",
                    "decision": decision,
                    "retryable": True,
                }
            )
        else:
            probe_platforms.append(platform)

    if not probe_platforms:
        return results

    probe_results = await check_platform_auth(probe_platforms, active=True)
    redo_platforms: list[str] = []
    for probe_result in probe_results:
        platform = str(probe_result["platform"])
        status = str(probe_result.get("status", "probe_failed"))
        fresh_cookie = read_effective_platform_cookie(platform)
        fresh_fingerprint = auth_cookie_fingerprint(fresh_cookie)
        if fresh_fingerprint != fingerprints[platform]:
            fingerprints[platform] = fresh_fingerprint
            redo_platforms.append(platform)
            continue
        fingerprint = fingerprints[platform]
        if status in {"authenticated", "expired", "missing", "probe_failed", "busy"}:
            probe = PlatformAuthProbe(
                platform=platform,
                fingerprint=fingerprint,
                status=status,
                credential_source=str(probe_result.get("credential_source", "none")),
                probed_at_mono=time.monotonic(),
                probed_at_utc=datetime.now(tz=UTC).isoformat(),
            )
            try:
                await workspace.save_platform_auth_probe(probe)
            except WorkspaceBusyError:
                results.append(
                    {
                        "platform": platform,
                        "status": "busy",
                        "decision": "block_ambiguous",
                        "retryable": True,
                    }
                )
                continue
        probe_result["decision"] = (
            "allow"
            if status == AUTHENTICATED
            else "require_login"
            if status in AUTH_REQUIRED_STATUSES
            else "block_ambiguous"
        )
        results.append(probe_result)

    if redo_platforms:
        redo_results = await check_platform_auth(list(dict.fromkeys(redo_platforms)), active=True)
        for probe_result in redo_results:
            platform = str(probe_result["platform"])
            status = str(probe_result.get("status", "probe_failed"))
            fresh_cookie = read_effective_platform_cookie(platform)
            fresh_fingerprint = auth_cookie_fingerprint(fresh_cookie)
            if fresh_fingerprint != fingerprints.get(platform):
                results.append(
                    {
                        "platform": platform,
                        "status": "probe_failed",
                        "decision": "block_ambiguous",
                        "retryable": True,
                        "message": "credentials changed during authentication probe",
                    }
                )
                continue
            if status in {"authenticated", "expired", "missing", "probe_failed", "busy"}:
                probe = PlatformAuthProbe(
                    platform=platform,
                    fingerprint=fresh_fingerprint,
                    status=status,
                    credential_source=str(probe_result.get("credential_source", "none")),
                    probed_at_mono=time.monotonic(),
                    probed_at_utc=datetime.now(tz=UTC).isoformat(),
                )
                try:
                    await workspace.save_platform_auth_probe(probe)
                except WorkspaceBusyError:
                    results.append(
                        {
                            "platform": platform,
                            "status": "busy",
                            "decision": "block_ambiguous",
                            "retryable": True,
                        }
                    )
                    continue
            probe_result["decision"] = (
                "allow"
                if status == AUTHENTICATED
                else "require_login"
                if status in AUTH_REQUIRED_STATUSES
                else "block_ambiguous"
            )
            results.append(probe_result)
    return results


def auth_required(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [result for result in results if result.get("status") in AUTH_REQUIRED_STATUSES]


def auth_probe_failures(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [result for result in results if result.get("status") == "probe_failed"]
