"""Platform authentication endpoints."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from greenflags.auth import check_platform_auth, login_platform_qrcode

router = APIRouter()


class AuthStatusRequest(BaseModel):
    platforms: list[str] = ["xhs", "zhihu", "tieba", "weibo"]
    active: bool = True


@router.post("/auth/status")
async def auth_status(request: AuthStatusRequest) -> dict:
    results = await check_platform_auth(request.platforms, active=request.active)
    return {"platforms": results}


@router.post("/auth/login/{platform}")
async def auth_login(platform: str) -> dict:
    return await login_platform_qrcode(platform)
