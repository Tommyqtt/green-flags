"""GET /api/health — service liveness check."""

from __future__ import annotations

import redis.asyncio as aioredis
from fastapi import APIRouter
from pydantic import BaseModel

from greenflags.config import get_settings

router = APIRouter()
settings = get_settings()


class HealthResponse(BaseModel):
    status: str
    services: dict[str, str]


@router.get("/api/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    services: dict[str, str] = {}

    # Redis ping
    try:
        r = aioredis.from_url(settings.redis_url, socket_connect_timeout=2)
        await r.ping()
        await r.aclose()
        services["redis"] = "ok"
    except Exception as exc:
        services["redis"] = f"error: {exc}"

    # Qdrant ping
    try:
        import httpx
        async with httpx.AsyncClient(timeout=2) as client:
            resp = await client.get(f"{settings.qdrant_url}/healthz")
            services["qdrant"] = "ok" if resp.status_code == 200 else f"http_{resp.status_code}"
    except Exception as exc:
        services["qdrant"] = f"error: {exc}"

    # MCP server ping (only if SSE transport)
    if settings.mcp_transport == "sse":
        try:
            import httpx
            async with httpx.AsyncClient(timeout=2) as client:
                resp = await client.get(f"{settings.mcp_server_url}/health")
                services["mcp_server"] = "ok" if resp.status_code == 200 else f"http_{resp.status_code}"
        except Exception as exc:
            services["mcp_server"] = f"error: {exc}"
    else:
        services["mcp_server"] = "stdio (not checked)"

    overall = "ok" if all(v == "ok" or "stdio" in v for v in services.values()) else "degraded"
    return HealthResponse(status=overall, services=services)
