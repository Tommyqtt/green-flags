from __future__ import annotations

from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest


def _response(payload: dict) -> Mock:
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = payload
    return response


def _fake_get(url: str, **_: object) -> Mock:
    if url.endswith("/api/health"):
        return _response({"status": "ok", "services": {"redis": "ok", "qdrant": "ok"}})
    if url.endswith("/api/sessions"):
        return _response({"sessions": []})
    return _response({})


def test_settings_view_maps_auth_status_and_only_loads_it_once() -> None:
    auth_payload = {
        "platforms": [
            {"platform": "xhs", "status": "authenticated"},
            {"platform": "zhihu", "status": "missing"},
            {"platform": "tieba", "status": "expired"},
            {"platform": "weibo", "status": "stub"},
        ]
    }
    with (
        patch("httpx.get", side_effect=_fake_get),
        patch("httpx.post", return_value=_response(auth_payload)) as post,
    ):
        app = AppTest.from_file("frontend/app.py", default_timeout=30).run()
        app.segmented_control[0].set_value("设置").run()

        assert not app.exception
        assert [title.value for title in app.title] == ["设置"]
        assert post.call_count == 1
        assert {button.label for button in app.button} >= {
            "重新登录",
            "登录",
            "暂不可用",
        }
        rendered_markdown = [element.value for element in app.markdown]
        assert sum(
            value.startswith('<div class="gf-platform-title">')
            for value in rendered_markdown
        ) == 4
        assert not any("当前会话已通过平台验证" in value for value in rendered_markdown)
        assert not any("检测到本地凭据" in value for value in rendered_markdown)

        app.segmented_control[1].set_value("深度核验").run()
        assert app.session_state["research_mode"] == "深度核验"
        assert post.call_count == 1


def test_settings_keep_one_platform_and_persist_across_views() -> None:
    auth_payload = {
        "platforms": [
            {"platform": platform, "status": "missing"}
            for platform in ("xhs", "zhihu", "tieba", "weibo")
        ]
    }
    with (
        patch("httpx.get", side_effect=_fake_get),
        patch("httpx.post", return_value=_response(auth_payload)),
    ):
        app = AppTest.from_file("frontend/app.py", default_timeout=30).run()
        app.segmented_control[0].set_value("设置").run()
        app.get("button_group")[2].set_value([]).run()

        assert not app.exception
        assert app.get("button_group")[2].value == ["xhs"]
        assert app.session_state["research_platforms_selected"] == ["xhs"]

        app.segmented_control[0].set_value("对话").run()
        app.segmented_control[0].set_value("设置").run()
        assert app.get("button_group")[2].value == ["xhs"]
