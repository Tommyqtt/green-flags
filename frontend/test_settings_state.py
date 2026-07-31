from __future__ import annotations

import pytest

from frontend.settings_state import auth_status_presentation, normalize_auth_results


@pytest.mark.parametrize(
    ("status", "label", "action"),
    [
        ("authenticated", "已登录", "重新登录"),
        ("configured", "已配置，待验证", "验证状态"),
        ("missing", "未登录", "登录"),
        ("expired", "登录已过期", "登录"),
        ("busy", "浏览器忙碌", "重试"),
        ("probe_failed", "状态检查失败", "重试"),
        ("stub", "暂不支持", None),
        ("unexpected", "状态未知", "重试"),
    ],
)
def test_auth_status_presentation(status: str, label: str, action: str | None) -> None:
    presentation = auth_status_presentation(status)

    assert presentation.label == label
    assert presentation.action == action


def test_normalize_auth_results_fills_missing_and_ignores_unknown_platforms() -> None:
    normalized = normalize_auth_results(
        {
            "platforms": [
                {"platform": "xhs", "status": "authenticated", "secret": "not-rendered"},
                {"platform": "bilibili", "status": "authenticated"},
            ]
        },
        ["xhs", "zhihu"],
    )

    assert normalized["xhs"]["status"] == "authenticated"
    assert normalized["zhihu"]["status"] == "probe_failed"
    assert "bilibili" not in normalized
