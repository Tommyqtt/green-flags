"""Backend-facing authentication lifecycle for MediaCrawler platforms."""

from __future__ import annotations

import asyncio
from typing import Any

from greenflags.config import get_settings
from greenflags.tools.mcp_client import close_mcp_client, get_mcp_client, mcp_client_use_lock

AUTHENTICATED = "authenticated"
AUTH_REQUIRED_STATUSES = frozenset({"missing", "expired"})

settings = get_settings()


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


async def login_platform_qrcode(platform: str) -> dict[str, Any]:
    """Run one explicit QR login operation through MCP server."""
    async with mcp_client_use_lock():
        client = get_mcp_client()
        await client.connect()
        try:
            return await client.call_tool("login_qrcode", {"platform": platform})
        except Exception as exc:
            return _probe_failure(platform, exc)
        finally:
            await close_mcp_client()


def auth_required(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [result for result in results if result.get("status") in AUTH_REQUIRED_STATUSES]


def auth_probe_failures(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [result for result in results if result.get("status") == "probe_failed"]
