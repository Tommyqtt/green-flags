"""Green Flags — chat-based research assistant.

A minimalist, ChatGPT-style shell for the Green Flags multi-agent pipeline:

- Conversational chat surface (`st.chat_message` / `st.chat_input`) that streams
  the live agent trace and renders cited Markdown reports inline.
- A session history rail backed by the FastAPI `/api/sessions` endpoints, so past
  conversations survive restarts and are one click away.
- A minimalist empty-state homepage with a small prompt library.
- The editorial "Warmth ↔ Precision" palette in both light and dark themes,
  toggleable from the sidebar.

The backend SSE contract in `backend/src/greenflags/api/chat.py` is the source of
truth for every event shape consumed here.
"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import streamlit as st

try:
    from frontend.protocol import (
        PendingTurnState,
        apply_stream_event,
        build_request_payload,
        finish_stream,
        new_pending_turn,
        renew_turn_after_auth,
        terminal_report,
    )
except ModuleNotFoundError:  # pragma: no cover - direct Streamlit script launch
    from protocol import (  # type: ignore[no-redef]
        PendingTurnState,
        apply_stream_event,
        build_request_payload,
        finish_stream,
        new_pending_turn,
        renew_turn_after_auth,
        terminal_report,
    )

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000")
HISTORY_VISIBLE_LIMIT = 6
PAUSED_MESSAGE = "本轮检索已暂停。你可以调整检索设置后重新提交。"

PLATFORM_NAMES = {
    "xhs": "小红书",
    "zhihu": "知乎",
    "tieba": "百度贴吧",
    "weibo": "微博",
}

RESEARCH_MODES: dict[str, dict[str, Any]] = {
    "快速概览": {
        "max_iterations": 1,
        "deep_mode": False,
        "description": "先找主要风险点，适合探索一个新话题。",
    },
    "标准调研": {
        "max_iterations": 2,
        "deep_mode": False,
        "description": "兼顾速度与证据覆盖，推荐用于大多数问题。",
    },
    "深度核验": {
        "max_iterations": 3,
        "deep_mode": True,
        "description": "扩大抓取并多轮复查，耗时更长。",
    },
}

st.set_page_config(
    page_title="绿旗助手 Green Flags",
    page_icon="🟢",
    layout="wide",
    initial_sidebar_state="expanded",
)


EXAMPLES: list[dict[str, str]] = [
    {
        "label": "签证 / VISA",
        "title": "日本签证避雷",
        "prompt": "我想避雷办理日本旅游签证，重点看材料、拒签原因和中介套路",
    },
    {
        "label": "租房 / RENT",
        "title": "租房合同避雷",
        "prompt": "在上海租房签合同前有什么避雷点，重点看押金和退租纠纷",
    },
    {
        "label": "医美 / MEDICAL",
        "title": "医美机构避雷",
        "prompt": "做医美项目怎么避雷，重点看机构资质、低价套餐和术后纠纷",
    },
    {
        "label": "留学 / STUDY",
        "title": "留学中介避雷",
        "prompt": "找留学中介怎么避雷，重点看退款条款和保录取承诺",
    },
]

AGENT_LABELS = {
    "clarifier": "CLARIFIER",
    "planner": "PLANNER",
    "searcher": "CRAWLER",
    "web_searcher": "WEB",
    "filter": "FILTER",
    "embedder": "DEDUP",
    "synthesizer": "SYNTHESIS",
    "reflector": "REVIEW",
}

USER_AVATAR = "👤"
AGENT_AVATAR = "🟢"

THEMES: dict[str, dict[str, str]] = {
    "light": {
        "paper": "#faf8f5",
        "surface": "#fffdf9",
        "surface_soft": "#f3efe9",
        "ink": "#141210",
        "muted": "#6b6560",
        "border": "#ddd8d0",
        "warm": "#c97b5a",
        "cool": "#4a6678",
    },
    "dark": {
        "paper": "#14120f",
        "surface": "#1c1915",
        "surface_soft": "#221e18",
        "ink": "#ece6dc",
        "muted": "#9b9285",
        "border": "#2c2823",
        "warm": "#d98c66",
        "cool": "#86a2b4",
    },
}


# ── Styling ──────────────────────────────────────────────────────────────────
def inject_design_system(dark: bool) -> None:
    theme = THEMES["dark" if dark else "light"]
    root_vars = "\n".join(f"          --{name}: {value};" for name, value in theme.items())
    st.markdown(
        f"""
        <style>
        @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=Newsreader:ital,opsz,wght@0,6..72,400;0,6..72,500;1,6..72,400&display=swap');

        :root {{
{root_vars}
          --display: "Newsreader", Georgia, serif;
          --body: "Newsreader", Georgia, serif;
          --mono: "IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, monospace;
          --ease: cubic-bezier(0.22, 1, 0.36, 1);
        }}

        .stApp {{
          background: var(--paper);
          color: var(--ink);
          font-family: var(--body);
        }}

        /* Keep the header present (transparent) so Streamlit can render the
           collapsed-sidebar reopen control. Hide the rest of the chrome. */
        [data-testid="stHeader"] {{
          background: transparent !important;
        }}
        [data-testid="stToolbar"],
        [data-testid="stDecoration"],
        [data-testid="stStatusWidget"],
        #MainMenu,
        footer {{
          visibility: hidden;
          height: 0;
          min-height: 0;
        }}
        [data-testid="stExpandSidebarButton"],
        [data-testid="collapsedControl"] {{
          visibility: visible !important;
          display: flex !important;
          align-items: center;
          justify-content: center;
          position: fixed !important;
          top: 0.85rem !important;
          left: 0.85rem !important;
          z-index: 1000001 !important;
          width: 2.4rem;
          height: 2.4rem;
          border: 1px solid var(--border) !important;
          border-radius: 0 !important;
          background: var(--surface) !important;
          color: var(--ink) !important;
          box-shadow: none !important;
        }}
        [data-testid="stExpandSidebarButton"] button,
        [data-testid="collapsedControl"] button {{
          visibility: visible !important;
          color: var(--ink) !important;
        }}

        .block-container {{
          max-width: 52rem;
          padding: 1.5rem 1.25rem 8rem;
        }}

        /* ── Sidebar ── */
        [data-testid="stSidebar"] {{
          background: var(--surface);
          border-right: 1px solid var(--border);
        }}
        [data-testid="stSidebar"] [data-testid="stSidebarContent"] {{
          padding: 1.25rem 0.9rem;
        }}
        [data-testid="stSidebar"] h1,
        [data-testid="stSidebar"] h2,
        [data-testid="stSidebar"] h3 {{
          color: var(--ink);
          font-family: var(--display);
          font-weight: 400;
        }}
        [data-testid="stSidebar"] p,
        [data-testid="stSidebar"] label,
        [data-testid="stSidebar"] .stCaptionContainer {{
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.7rem;
          letter-spacing: 0.05em;
        }}

        /* ── Brand ── */
        .gf-brand {{
          font-family: var(--display);
          font-size: 1.35rem;
          line-height: 1;
          color: var(--ink);
        }}
        .gf-brand small {{
          display: block;
          margin-top: 0.3rem;
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.62rem;
          letter-spacing: 0.14em;
          text-transform: uppercase;
        }}
        .gf-rail-label {{
          margin: 1.1rem 0 0.35rem;
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.62rem;
          letter-spacing: 0.14em;
          text-transform: uppercase;
        }}
        .gf-history-meta,
        .gf-setting-summary {{
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.64rem;
          line-height: 1.55;
          letter-spacing: 0.02em;
        }}
        .gf-setting-summary {{
          margin: 0.45rem 0 0;
          padding: 0.55rem 0;
          border-top: 1px solid var(--border);
          border-bottom: 1px solid var(--border);
        }}

        /* ── Homepage hero ── */
        .gf-hero {{
          display: grid;
          gap: 1.1rem;
          padding: 4.5rem 0 2rem;
          justify-items: center;
          text-align: center;
        }}
        .gf-hero .kicker {{
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.68rem;
          letter-spacing: 0.16em;
          text-transform: uppercase;
        }}
        .gf-hero h1 {{
          max-width: 34rem;
          margin: 0;
          font-family: var(--display);
          font-size: clamp(2rem, 5vw, 3.1rem);
          font-weight: 400;
          line-height: 1.08;
          color: var(--ink);
        }}
        .gf-hero p {{
          max-width: 30rem;
          margin: 0;
          color: var(--muted);
          font-size: 1.02rem;
          line-height: 1.6;
        }}
        .gf-gradient {{
          width: 8rem;
          height: 2px;
          background: linear-gradient(90deg, var(--warm), var(--cool));
        }}

        /* ── Chat messages ── */
        [data-testid="stChatMessage"] {{
          background: transparent;
          padding: 0.35rem 0 1rem;
          gap: 0.75rem;
        }}
        [data-testid="stChatMessageAvatar"] {{
          background: var(--surface_soft);
          border: 1px solid var(--border);
          color: var(--ink);
          font-family: var(--display);
          font-size: 0.95rem;
        }}
        [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] p,
        [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] li {{
          color: var(--ink);
          font-family: var(--body);
          font-size: 1.02rem;
          line-height: 1.68;
        }}

        [data-testid="stMarkdownContainer"] h1,
        [data-testid="stMarkdownContainer"] h2,
        [data-testid="stMarkdownContainer"] h3 {{
          color: var(--ink);
          font-family: var(--display);
          font-weight: 400;
        }}
        [data-testid="stMarkdownContainer"] blockquote {{
          margin-left: 0;
          border-left: 2px solid var(--warm);
          padding-left: 0.9rem;
          color: var(--muted);
        }}
        [data-testid="stMarkdownContainer"] a {{
          color: var(--cool);
          text-decoration: underline;
          text-underline-offset: 2px;
        }}

        .gf-role {{
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.6rem;
          letter-spacing: 0.14em;
          text-transform: uppercase;
          margin-bottom: 0.15rem;
        }}
        .gf-trace-line {{
          display: grid;
          grid-template-columns: 6.5rem 1fr;
          gap: 0.7rem;
          padding: 0.18rem 0;
          font-family: var(--mono);
          font-size: 0.74rem;
          color: var(--ink);
        }}
        .gf-trace-line b {{
          color: var(--warm);
          font-weight: 500;
        }}

        /* ── Inputs & buttons ── */
        [data-testid="stChatInput"] textarea,
        .stTextArea textarea,
        .stTextInput input,
        [data-baseweb="select"] > div {{
          border: 1px solid var(--border) !important;
          border-radius: 0 !important;
          background: var(--surface) !important;
          box-shadow: none !important;
          color: var(--ink) !important;
          font-family: var(--body) !important;
        }}
        [data-testid="stChatInput"] {{
          background: var(--surface) !important;
          border: 1px solid var(--border);
          border-radius: 0;
        }}
        [data-testid="stChatInput"] > div {{
          background: var(--surface) !important;
        }}
        [data-testid="stBottom"],
        [data-testid="stBottom"] > div,
        [data-testid="stBottomBlockContainer"] {{
          background: var(--paper) !important;
        }}
        [data-testid="stBottom"]::before {{
          background: linear-gradient(
            to bottom,
            transparent,
            var(--paper) 45%
          ) !important;
        }}

        .stButton > button,
        .stDownloadButton > button {{
          min-height: 2.35rem;
          border: 1px solid var(--border) !important;
          border-radius: 0 !important;
          background: transparent !important;
          box-shadow: none !important;
          color: var(--ink) !important;
          font-family: var(--mono) !important;
          font-size: 0.68rem !important;
          letter-spacing: 0.06em !important;
          text-transform: uppercase !important;
          text-align: left;
          transition: background 0.4s var(--ease), color 0.4s var(--ease);
        }}
        .stButton > button:hover,
        .stDownloadButton > button:hover {{
          background: var(--ink) !important;
          color: var(--paper) !important;
          border-color: var(--ink) !important;
        }}
        .stButton > button[kind="primary"] {{
          border-color: var(--warm) !important;
          color: var(--warm) !important;
        }}

        /* The composer keeps one action in one place: send becomes pause. */
        [data-testid="stForm"] {{
          position: sticky;
          bottom: 1rem;
          z-index: 20;
          padding: 0.55rem;
          border: 1px solid var(--border) !important;
          border-radius: 0 !important;
          background: var(--surface);
          box-shadow: none !important;
        }}
        [data-testid="stForm"] [data-testid="stHorizontalBlock"] {{
          align-items: end;
          gap: 0.45rem;
        }}
        [data-testid="stForm"] .stButton > button {{
          min-height: 2.72rem;
          text-align: center;
        }}

        [data-testid="stExpander"],
        [data-testid="stStatusWidget"],
        [data-testid="stStatus"] {{
          border: 1px solid var(--border);
          border-radius: 0;
          background: var(--surface);
          box-shadow: none;
        }}
        .stAlert {{
          border: 1px solid var(--border);
          border-radius: 0;
          background: var(--surface);
          color: var(--ink);
        }}
        hr {{ border-color: var(--border); }}
        </style>
        """,
        unsafe_allow_html=True,
    )


# ── State ────────────────────────────────────────────────────────────────────
def init_state() -> None:
    st.session_state.setdefault("session_id", f"gf-{uuid.uuid4().hex[:8]}")
    st.session_state.setdefault("topic_id", None)
    st.session_state.setdefault("messages", [])
    st.session_state.setdefault("dark", False)
    st.session_state.setdefault("pending_auth", [])
    st.session_state.setdefault("pending_request", None)
    st.session_state.setdefault("auth_query", None)
    st.session_state.setdefault("active_run", None)
    st.session_state.setdefault("pending_turn", None)
    st.session_state.setdefault("pending_correlation", None)
    st.session_state.setdefault("confirm_delete_session", None)


def new_chat() -> None:
    st.session_state["session_id"] = f"gf-{uuid.uuid4().hex[:8]}"
    st.session_state["topic_id"] = None
    st.session_state["messages"] = []
    st.session_state["pending_auth"] = []
    st.session_state["pending_request"] = None
    st.session_state["auth_query"] = None
    st.session_state["active_run"] = None
    st.session_state["pending_turn"] = None
    st.session_state["pending_correlation"] = None
    st.session_state["confirm_delete_session"] = None


# ── Backend I/O ──────────────────────────────────────────────────────────────
def api_get(path: str) -> Any | None:
    try:
        response = httpx.get(f"{BACKEND_URL}{path}", timeout=10)
        response.raise_for_status()
        return response.json()
    except Exception:  # pragma: no cover - UI surface; backend may be down
        return None


def api_delete(path: str) -> bool:
    try:
        response = httpx.delete(f"{BACKEND_URL}{path}", timeout=15)
        response.raise_for_status()
        return True
    except Exception as exc:  # pragma: no cover - UI surface; backend may be down
        st.toast(f"删除失败: {exc}", icon="⚠️")
        return False


def load_session(session_id: str) -> None:
    detail = api_get(f"/api/sessions/{session_id}")
    if not detail:
        st.toast("无法加载该会话", icon="⚠️")
        return
    st.session_state["session_id"] = session_id
    st.session_state["topic_id"] = detail.get("topic_id")
    st.session_state["messages"] = [
        {"role": msg["role"], "content": msg["content"]}
        for msg in detail.get("messages", [])
        if msg.get("content")
    ]
    st.session_state["pending_auth"] = []
    st.session_state["pending_request"] = None
    st.session_state["pending_turn"] = None
    st.session_state["pending_correlation"] = None


def trace_line(event_type: str, payload: dict[str, Any]) -> str | None:
    if event_type == "agent_start":
        name = payload.get("name", "agent")
        return f"{AGENT_LABELS.get(name, name.upper())}|正在运行"
    if event_type == "turn_classified":
        intent = str(payload.get("intent", "unknown")).replace("_", " ")
        return f"ROUTE|{intent} · {float(payload.get('confidence', 0) or 0):.2f}"
    if event_type == "goal_contract":
        targets = payload.get("evidence_targets", [])
        count = len(targets) if isinstance(targets, list) else 0
        return f"GOAL|{payload.get('turn_intent', 'research')} · {count} 目标"
    if event_type == "memory_used":
        return (
            f"MEMORY|{payload.get('prior_evidence_count', 0)} 已存 · "
            f"{payload.get('retrieved_evidence_count', 0)} 检索"
        )
    if event_type == "rag_retrieval":
        return (
            f"RAG|{payload.get('topic_results', 0)} 证据 · "
            f"{payload.get('report_results', 0)} 报告"
        )
    if event_type == "plan":
        groups = payload.get("keyword_groups", [])
        angles = [str(g.get("angle", "")) for g in groups[:4] if isinstance(g, dict)]
        return f"PLAN|{' / '.join(angles) if angles else '搜索计划就绪'}"
    if event_type == "tool_call":
        tool = payload.get("tool") or payload.get("name") or "tool"
        return f"TOOL|调用 {tool}"
    if event_type == "tool_result":
        posts = payload.get("posts")
        comments = payload.get("comments")
        if posts is not None or comments is not None:
            return f"RESULT|{posts or 0} 帖子 · {comments or 0} 评论"
        return None
    if event_type == "reflection":
        score = float(payload.get("score", 0) or 0)
        status = "充分" if payload.get("is_sufficient", True) else "继续迭代"
        return f"REVIEW|评分 {score:.2f} · {status}"
    if event_type == "auth_required":
        names = ", ".join(str(p.get("platform", "?")) for p in payload.get("platforms", []))
        return f"AUTH|需登录: {names}"
    if event_type == "recovery" and payload.get("kind") == "auth_busy":
        return "AUTH|浏览器忙碌，请稍后重试"
    if event_type == "cache_hit":
        return "CACHE|返回缓存报告"
    if event_type == "chat_reply":
        return "CHAT|回复中"
    if event_type == "run_paused":
        return "PAUSE|已暂停当前检索"
    if event_type == "error":
        return f"ERROR|{payload.get('message', 'unknown error')}"
    return None


def render_trace_line(line: str, target: Callable[[str], None]) -> None:
    label, _, text = line.partition("|")
    target(
        f'<div class="gf-trace-line"><b>{label}</b><span>{text}</span></div>',
    )


def _stream_chat_worker(
    payload: dict[str, Any],
    event_queue: queue.Queue[dict[str, Any]],
    stop_event: threading.Event,
) -> None:
    """Read SSE off the Streamlit thread so the composer remains interactive."""

    completed = False
    try:
        with httpx.Client(timeout=600) as client:
            with client.stream("POST", f"{BACKEND_URL}/api/chat", json=payload) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    if stop_event.is_set():
                        break
                    if not line.startswith("data: "):
                        continue
                    raw = line[6:]
                    if raw == "[DONE]":
                        completed = True
                        event_queue.put({"kind": "done"})
                        break
                    try:
                        event = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    event_queue.put({"kind": "event", "event": event})
    except Exception as exc:  # pragma: no cover - network behavior is integration-tested
        if not stop_event.is_set():
            event_queue.put({"kind": "error", "message": str(exc)})
    finally:
        event_queue.put({"kind": "closed", "completed": completed})


def start_chat_run(
    query: str,
    platforms: list[str],
    max_iter: int,
    deep_mode: bool,
) -> None:
    pending_turn = st.session_state.get("pending_turn")
    reconnecting = bool(
        pending_turn
        and pending_turn.get("query") == query
        and pending_turn.get("session_id") == st.session_state["session_id"]
        and PendingTurnState(pending_turn["state"])
        is PendingTurnState.DISCONNECTED_RETRYABLE
    )
    prepared_auth_retry = bool(
        pending_turn
        and pending_turn.get("query") == query
        and pending_turn.get("session_id") == st.session_state["session_id"]
        and PendingTurnState(pending_turn["state"]) is PendingTurnState.CREATED
        and pending_turn.get("user_message_recorded")
    )
    if not reconnecting and not prepared_auth_retry:
        pending_turn = new_pending_turn(
            query=query,
            session_id=st.session_state["session_id"],
            topic_id=st.session_state.get("topic_id"),
        )
    payload = build_request_payload(
        pending_turn,
        platforms=platforms,
        max_iterations=max_iter,
        deep_mode=deep_mode,
        correlation=st.session_state.get("pending_correlation"),
    )
    st.session_state["pending_turn"] = pending_turn
    event_queue: queue.Queue[dict[str, Any]] = queue.Queue()
    stop_event = threading.Event()
    thread = threading.Thread(
        target=_stream_chat_worker,
        args=(payload, event_queue, stop_event),
        name=f"greenflags-{pending_turn['session_id']}",
        daemon=True,
    )
    if not pending_turn.get("user_message_recorded"):
        st.session_state["messages"].append({"role": "user", "content": query})
        pending_turn["user_message_recorded"] = True
    st.session_state["active_run"] = {
        "payload": payload,
        "query": query,
        "queue": event_queue,
        "stop_event": stop_event,
        "thread": thread,
        "turn": pending_turn,
        "trace_lines": [],
        "run_id": None,
        "report": terminal_report(pending_turn),
        "auth_required": False,
        "auth_busy": False,
        "auth_retry_exhausted": False,
        "pending_auth": [],
        "topic_id": pending_turn.get("topic_id"),
        "paused": False,
        "pause_requested": False,
        "finished": False,
        "error": None,
        "network_error": None,
        "conflict": False,
    }
    thread.start()


def drain_active_run() -> dict[str, Any] | None:
    job = st.session_state.get("active_run")
    if not job:
        return None
    while True:
        try:
            item = job["queue"].get_nowait()
        except queue.Empty:
            break
        kind = item.get("kind")
        if kind == "event":
            event = item.get("event") or {}
            if not apply_stream_event(job["turn"], event):
                continue
            event_type = str(event.get("type") or "")
            payload = event.get("payload") or {}
            rendered = trace_line(event_type, payload)
            if rendered:
                job["trace_lines"].append(rendered)
            workspace = payload.get("workspace") or {}
            job["run_id"] = workspace.get("run_id") or payload.get("run_id") or job["run_id"]
            job["topic_id"] = (
                job["turn"].get("topic_id")
                or workspace.get("topic_id")
                or job["topic_id"]
            )
            if event_type == "auth_required":
                job["auth_required"] = True
                job["pending_auth"] = payload.get("platforms", [])
            elif event_type == "recovery" and payload.get("kind") == "auth_busy":
                job["auth_busy"] = True
            elif event_type == "final_report":
                job["report"] = payload
            elif event_type == "chat_reply":
                job["report"] = {"markdown": payload.get("message", ""), "chitchat": True}
            elif event_type == "run_paused":
                job["paused"] = True
            elif event_type == "turn_conflict":
                job["conflict"] = True
                job["error"] = job["turn"].get("assistant_error")
            elif event_type == "error":
                job["error"] = payload.get("message")
                job["auth_retry_exhausted"] = payload.get("code") == "auth_retry_exhausted"
        elif kind == "error":
            job["network_error"] = item.get("message")
        elif kind == "done":
            finish_stream(job["turn"], saw_done=True)
            job["finished"] = True
        elif kind == "closed" and not item.get("completed"):
            finish_stream(job["turn"], saw_done=False)
            job["finished"] = True
            if job["pause_requested"]:
                job["paused"] = True
    return job


def finish_active_run(job: dict[str, Any]) -> None:
    turn = job["turn"]
    state = PendingTurnState(turn["state"])
    st.session_state["session_id"] = turn["session_id"]
    st.session_state["topic_id"] = turn.get("topic_id")
    st.session_state["pending_correlation"] = turn.get("pending_correlation")
    if job.get("auth_required"):
        turn["state"] = PendingTurnState.DISCONNECTED_RETRYABLE
        st.session_state["pending_turn"] = turn
        st.session_state["pending_auth"] = job.get("pending_auth", [])
        st.session_state["pending_request"] = job["payload"]
        st.session_state["auth_query"] = job["query"]
    else:
        report = job.get("report") or {}
        markdown = report.get("markdown") or report.get("summary") or ""
        downloadable = bool(markdown) and not report.get("chitchat")
        retryable = False
        if job.get("paused") or job.get("pause_requested"):
            markdown = PAUSED_MESSAGE
            downloadable = False
            retryable = True
        elif state is PendingTurnState.CONFLICT:
            markdown = turn.get("assistant_error") or "请求身份冲突，本轮未启动研究。"
            downloadable = False
        elif state is PendingTurnState.DISCONNECTED_RETRYABLE:
            detail = job.get("network_error") or "连接意外关闭"
            markdown = f"连接中断，可安全重试本轮请求：{detail}"
            downloadable = False
            retryable = True
        elif state is PendingTurnState.FAILED or job.get("error"):
            markdown = f"运行出错: {job['error']}"
            downloadable = False
            retryable = not job.get("auth_retry_exhausted")
        if job.get("auth_busy"):
            markdown = "浏览器忙碌，请稍后重试。本次不会自动打开登录二维码。"
            downloadable = False
            retryable = True
        elif job.get("auth_retry_exhausted"):
            markdown = "登录恢复重试次数已用尽。请提交新的研究请求后再试。"
            downloadable = False
            retryable = False
        elif not markdown:
            markdown = "（本轮未生成报告）"
            downloadable = False
            retryable = True
        st.session_state["messages"].append(
            {
                "role": "assistant",
                "content": markdown,
                "downloadable": downloadable,
                "retryable": retryable,
                "query": job.get("query"),
                "trace": []
                if report.get("chitchat")
                else list(job.get("trace_lines") or []),
            }
        )
        if state is PendingTurnState.DISCONNECTED_RETRYABLE:
            st.session_state["pending_turn"] = turn
        else:
            st.session_state["pending_turn"] = None
    st.session_state["active_run"] = None


def request_run_pause() -> None:
    job = drain_active_run()
    if not job or job.get("finished"):
        return
    job["pause_requested"] = True
    run_id = job.get("run_id")
    if run_id:
        try:
            response = httpx.post(
                f"{BACKEND_URL}/api/chat/runs/{run_id}/pause",
                timeout=10,
            )
            response.raise_for_status()
        except Exception as exc:  # pragma: no cover - UI surface
            job["error"] = f"暂停请求失败: {exc}"
            job["pause_requested"] = False
            return
    job["stop_event"].set()
    job["turn"]["state"] = PendingTurnState.CANCELLED
    job["paused"] = True
    job["finished"] = True


# ── Rendering ────────────────────────────────────────────────────────────────
def delete_session_action(session_id: str) -> None:
    """Delete a session on the backend and reset local state if it was active."""
    if api_delete(f"/api/sessions/{session_id}"):
        st.toast("已删除会话", icon="🗑️")
        if session_id == st.session_state.get("session_id"):
            new_chat()
    st.session_state["confirm_delete_session"] = None


def render_session_row(item: dict[str, Any], current: str, run_active: bool) -> None:
    sid = item["session_id"]
    title = item.get("title") or "未命名主题"
    marker = "● " if sid == current else ""
    select_col, delete_col = st.columns([0.82, 0.18])
    with select_col:
        if st.button(f"{marker}{title}", key=f"sess-{sid}", use_container_width=True):
            load_session(sid)
            st.rerun()
    with delete_col:
        if st.button("✕", key=f"del-{sid}", use_container_width=True, disabled=run_active):
            st.session_state["confirm_delete_session"] = sid
            st.rerun()


def render_history_rail(current: str, run_active: bool) -> None:
    data = api_get("/api/sessions") or {}
    sessions = data.get("sessions", []) if isinstance(data, dict) else []

    st.markdown('<div class="gf-rail-label">历史会话</div>', unsafe_allow_html=True)

    pending_delete = st.session_state.get("confirm_delete_session")
    if pending_delete:
        target = next((s for s in sessions if s["session_id"] == pending_delete), None)
        label = (target or {}).get("title") or "该会话"
        st.markdown(
            f'<div class="gf-history-meta">确认删除「{label}」及其研究记忆？此操作不可撤销。</div>',
            unsafe_allow_html=True,
        )
        confirm_col, cancel_col = st.columns(2)
        with confirm_col:
            if st.button("确认删除", key="confirm-delete", use_container_width=True):
                delete_session_action(pending_delete)
                st.rerun()
        with cancel_col:
            if st.button("取消", key="cancel-delete", use_container_width=True):
                st.session_state["confirm_delete_session"] = None
                st.rerun()
        return

    if not sessions:
        st.caption("暂无历史会话")
        return

    visible = sessions[:HISTORY_VISIBLE_LIMIT]
    overflow = sessions[HISTORY_VISIBLE_LIMIT:]
    for item in visible:
        render_session_row(item, current, run_active)
    if overflow:
        with st.expander(f"更多历史 · {len(overflow)}", expanded=False):
            for item in overflow:
                render_session_row(item, current, run_active)


def render_research_settings() -> tuple[list[str], int, bool]:
    st.markdown('<div class="gf-rail-label">检索设置</div>', unsafe_allow_html=True)

    mode_names = list(RESEARCH_MODES)
    mode = st.radio(
        "检索深度",
        mode_names,
        index=1,
        captions=[RESEARCH_MODES[name]["description"] for name in mode_names],
        key="research_mode",
    )
    platforms = st.multiselect(
        "检索平台",
        options=list(PLATFORM_NAMES),
        default=["xhs", "zhihu"],
        format_func=lambda code: PLATFORM_NAMES.get(code, code),
        key="research_platforms",
    )
    resolved = platforms or ["xhs", "zhihu"]
    cfg = RESEARCH_MODES[mode]
    platform_text = "、".join(PLATFORM_NAMES.get(code, code) for code in resolved)
    depth_hint = "多轮深挖" if cfg["deep_mode"] else f"{cfg['max_iterations']} 轮检索"
    st.markdown(
        f'<div class="gf-setting-summary">将在 {platform_text} 上做{mode}（{depth_hint}）。</div>',
        unsafe_allow_html=True,
    )
    return resolved, cfg["max_iterations"], cfg["deep_mode"]


def render_sidebar(run_active: bool) -> tuple[list[str], int, bool]:
    with st.sidebar:
        st.markdown(
            '<div class="gf-brand">绿旗助手<small>Green Flags · 避雷研究</small></div>',
            unsafe_allow_html=True,
        )
        st.write("")
        if st.button("＋ 新对话", use_container_width=True, key="new_chat", disabled=run_active):
            new_chat()
            st.rerun()

        render_history_rail(st.session_state["session_id"], run_active)

        platforms, max_iter, deep_mode = render_research_settings()

        st.markdown('<div class="gf-rail-label">外观</div>', unsafe_allow_html=True)
        st.toggle("深色模式", key="dark")

        st.markdown('<div class="gf-rail-label">导出</div>', unsafe_allow_html=True)
        messages = st.session_state.get("messages") or []
        export_payload = json.dumps(
            {
                "session_id": st.session_state.get("session_id"),
                "topic_id": st.session_state.get("topic_id"),
                "messages": messages,
            },
            ensure_ascii=False,
            indent=2,
        )
        st.download_button(
            "导出对话 (JSON)",
            data=export_payload,
            file_name=f"{st.session_state.get('session_id', 'chat')}.json",
            mime="application/json",
            use_container_width=True,
            disabled=not messages,
        )

        st.write("")
        st.caption(f"后端 · {BACKEND_URL}")

    return platforms, max_iter, deep_mode


def render_home() -> None:
    st.markdown(
        """
        <div class="gf-hero">
          <div class="kicker">Multi-agent · Chinese UGC research</div>
          <h1>先聊清楚，再深挖任何一个避雷点。</h1>
          <p>用自然语言提问，Green Flags 会跨小红书 / 知乎等平台检索真实评论，过滤推广，输出带引用的避雷报告。</p>
          <div class="gf-gradient"></div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    cols = st.columns(2)
    for idx, item in enumerate(EXAMPLES):
        with cols[idx % 2]:
            if st.button(
                f"{item['label']}\n{item['title']}",
                key=f"ex-{idx}",
                use_container_width=True,
            ):
                st.session_state["pending_prompt"] = item["prompt"]
                st.rerun()


def render_transcript() -> None:
    for idx, msg in enumerate(st.session_state["messages"]):
        role = msg["role"]
        avatar = USER_AVATAR if role == "user" else AGENT_AVATAR
        label = "YOU" if role == "user" else "GREEN FLAGS"
        with st.chat_message(role, avatar=avatar):
            st.markdown(f'<div class="gf-role">{label}</div>', unsafe_allow_html=True)
            st.markdown(msg["content"])
            if msg.get("downloadable"):
                st.download_button(
                    "下载 Markdown",
                    data=msg["content"],
                    file_name="green-flags-report.md",
                    mime="text/markdown",
                    key=f"dl-{idx}",
                )


def render_auth_panel() -> None:
    pending = st.session_state.get("pending_auth") or []
    if not pending:
        return
    st.warning("需要先登录对应平台，本轮爬取才能继续。")
    for item in pending:
        platform = item.get("platform", "unknown")
        message = item.get("message", "")
        col_a, col_b = st.columns([0.68, 0.32])
        with col_a:
            st.caption(f"{platform}: {item.get('status', '')} {message}")
        with col_b:
            if st.button(f"登录 {platform}", key=f"login-{platform}", use_container_width=True):
                with st.spinner(f"等待 {platform} 登录…"):
                    try:
                        resp = httpx.post(
                            f"{BACKEND_URL}/api/auth/login/{platform}", timeout=700
                        )
                        resp.raise_for_status()
                        result = resp.json()
                    except Exception as exc:  # pragma: no cover - UI surface
                        st.error(f"{platform} 登录失败: {exc}")
                    else:
                        if result.get("status") == "authenticated":
                            st.session_state["pending_auth"] = [
                                a for a in pending if a.get("platform") != platform
                            ]
                            if not st.session_state["pending_auth"]:
                                pending_turn = st.session_state.get("pending_turn")
                                if pending_turn:
                                    st.session_state["pending_turn"] = renew_turn_after_auth(
                                        pending_turn
                                    )
                                st.session_state["pending_prompt"] = st.session_state.pop(
                                    "auth_query", None
                                )
                            st.rerun()
                        else:
                            st.error(result.get("message", f"{platform} 登录未通过验证"))


def render_active_run() -> None:
    """Render the live assistant turn, poll the worker, and offer a pause button."""
    job = drain_active_run()
    if not job:
        return

    with st.chat_message("assistant", avatar=AGENT_AVATAR):
        st.markdown('<div class="gf-role">GREEN FLAGS</div>', unsafe_allow_html=True)
        trace_box = st.container()
        with trace_box:
            if job["trace_lines"]:
                for line in job["trace_lines"][-20:]:
                    render_trace_line(line, lambda html: st.markdown(html, unsafe_allow_html=True))
            else:
                st.markdown('<div class="gf-trace-line"><b>START</b><span>正在连接…</span></div>',
                            unsafe_allow_html=True)

        if job.get("finished"):
            finish_active_run(job)
            st.rerun()
            return

        if st.button("■ 暂停当前检索", key="pause-run", use_container_width=True):
            request_run_pause()
            st.rerun()
            return

    time.sleep(0.5)
    st.rerun()


def main() -> None:
    init_state()
    inject_design_system(st.session_state["dark"])

    job = st.session_state.get("active_run")
    run_active = bool(job) and not job.get("finished")

    platforms, max_iter, deep_mode = render_sidebar(run_active)

    prompt = st.chat_input(
        "向绿旗助手提问，例如：我想避雷办理日本旅游签证…",
        disabled=run_active,
    )
    pending = st.session_state.pop("pending_prompt", None)
    query = (prompt or pending or "").strip()

    if query and not run_active:
        start_chat_run(query, platforms, max_iter, deep_mode)
        st.rerun()

    has_history = bool(st.session_state["messages"]) or st.session_state.get("active_run")
    if has_history:
        render_transcript()
    else:
        render_home()

    render_auth_panel()

    if st.session_state.get("active_run"):
        render_active_run()


if __name__ == "__main__":
    main()
