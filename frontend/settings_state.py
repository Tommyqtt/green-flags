"""Pure presentation helpers for the Streamlit settings page."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AuthStatusPresentation:
    label: str
    color: str
    icon: str
    action: str | None


AUTH_STATUS_PRESENTATIONS: dict[str, AuthStatusPresentation] = {
    "authenticated": AuthStatusPresentation(
        "已登录", "green", ":material/check_circle:", "重新登录"
    ),
    "configured": AuthStatusPresentation(
        "已配置，待验证", "blue", ":material/pending:", "验证状态"
    ),
    "missing": AuthStatusPresentation(
        "未登录", "orange", ":material/login:", "登录"
    ),
    "expired": AuthStatusPresentation(
        "登录已过期", "red", ":material/error:", "登录"
    ),
    "busy": AuthStatusPresentation(
        "浏览器忙碌", "orange", ":material/hourglass_top:", "重试"
    ),
    "probe_failed": AuthStatusPresentation(
        "状态检查失败", "red", ":material/warning:", "重试"
    ),
    "stub": AuthStatusPresentation(
        "暂不支持", "gray", ":material/block:", None
    ),
}

UNKNOWN_AUTH_STATUS = AuthStatusPresentation(
    "状态未知", "gray", ":material/help:", "重试"
)


def auth_status_presentation(status: str | None) -> AuthStatusPresentation:
    """Return stable Chinese UI copy for a backend authentication status."""

    return AUTH_STATUS_PRESENTATIONS.get(str(status or ""), UNKNOWN_AUTH_STATUS)


def normalize_auth_results(
    payload: Any, platforms: list[str]
) -> dict[str, dict[str, Any]]:
    """Normalize a backend auth payload and retain one safe row per platform."""

    raw_results = payload.get("platforms", []) if isinstance(payload, dict) else []
    indexed = {
        str(item.get("platform")): dict(item)
        for item in raw_results
        if isinstance(item, dict) and item.get("platform") in platforms
    }
    normalized: dict[str, dict[str, Any]] = {}
    for platform in platforms:
        result = indexed.get(platform)
        if result is None:
            result = {
                "platform": platform,
                "status": "probe_failed",
                "message": "未返回平台状态。",
            }
        result["platform"] = platform
        result["status"] = str(result.get("status") or "probe_failed")
        normalized[platform] = result
    return normalized
