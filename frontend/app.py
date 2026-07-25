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
VIEW_CHAT = "对话"
VIEW_REPORTS = "报告"
VIEW_ABOUT = "关于"
SHELL_VIEWS = (VIEW_CHAT, VIEW_REPORTS, VIEW_ABOUT)

CAPABILITY_CHIPS = [
    "小红书 · 知乎 · 贴吧 · 微博",
    "多智能体检索",
    "证据引用",
    "推广过滤",
    "研究记忆",
    "Markdown 报告",
]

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
    initial_sidebar_state="auto",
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

EXAMPLE_CATEGORIES: list[dict[str, Any]] = [
    {
        "label": "出行 · 签证",
        "examples": [
            {
                "title": "日本签证避雷",
                "desc": "材料清单、拒签原因和中介套路",
                "prompt": "我想避雷办理日本旅游签证，重点看材料、拒签原因和中介套路",
            },
            {
                "title": "跟团游避雷",
                "desc": "低价团、强制购物和行程缩水",
                "prompt": "报云南跟团游怎么避雷，重点看低价团套路、强制购物和行程缩水",
            },
        ],
    },
    {
        "label": "居住 · 合同",
        "examples": [
            {
                "title": "租房合同避雷",
                "desc": "押金条款和退租纠纷",
                "prompt": "在上海租房签合同前有什么避雷点，重点看押金和退租纠纷",
            },
            {
                "title": "装修公司避雷",
                "desc": "增项加价、拖延工期和售后推诿",
                "prompt": "找装修公司怎么避雷，重点看增项加价、拖延工期和售后纠纷",
            },
        ],
    },
    {
        "label": "健康 · 医美",
        "examples": [
            {
                "title": "医美机构避雷",
                "desc": "机构资质、低价套餐和术后纠纷",
                "prompt": "做医美项目怎么避雷，重点看机构资质、低价套餐和术后纠纷",
            },
            {
                "title": "口腔正畸避雷",
                "desc": "过度治疗和分期付款陷阱",
                "prompt": "做牙齿矫正怎么避雷，重点看过度治疗、医生资质和分期付款陷阱",
            },
        ],
    },
    {
        "label": "教育 · 留学",
        "examples": [
            {
                "title": "留学中介避雷",
                "desc": "退款条款和保录取承诺",
                "prompt": "找留学中介怎么避雷，重点看退款条款和保录取承诺",
            },
            {
                "title": "考证培训避雷",
                "desc": "包过承诺和退费难",
                "prompt": "报考证培训班怎么避雷，重点看包过承诺、贷款分期和退费难",
            },
        ],
    },
]

FOLLOW_UP_PROMPTS = [
    "把刚才的风险按严重程度排序，并给我行动清单",
    "只保留有明确引用的结论，删掉不确定内容",
    "继续深挖评论区里反复出现的坑",
    "帮我生成一份可以发给朋友的简短版本",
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
        "paper": "#f6f7f4",
        "surface": "#ffffff",
        "surface_soft": "#eef3ef",
        "ink": "#141210",
        "muted": "#626a62",
        "border": "#d8dfd8",
        "warm": "#b96d4f",
        "cool": "#426b61",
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
def _legacy_inject_design_system(dark: bool) -> None:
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


# Later definition intentionally overrides the early CSS block after the Vibe shell merge.
def inject_design_system(dark: bool) -> None:
    theme = THEMES["dark" if dark else "light"]
    root_vars = "\n".join(f"          --{name}: {value};" for name, value in theme.items())
    surface_raised = "#ffffff" if not dark else "#24211d"
    surface_input = "#ffffff" if not dark else "#191713"
    ink_soft = "#3d3932" if not dark else "#d6cec2"
    danger = "#c34e4e" if not dark else "#ff8b83"
    success = "#4f7b61" if not dark else "#8fcaa2"
    warning = "#a96f2e" if not dark else "#e7b36e"
    focus = "#c2714f" if not dark else "#f0a678"
    primary_text = "#fffdf9" if not dark else "#14120f"
    hero_glow = "rgba(194,113,79,0.10)" if not dark else "rgba(217,140,102,0.12)"
    shadow_alpha = "0.10" if not dark else "0.34"
    st.markdown(
        f"""
        <style>
        @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=Newsreader:opsz,wght@6..72,400;6..72,500;6..72,600&display=swap');
        :root {{
{root_vars}
          --surface-raised: {surface_raised};
          --surface-input: {surface_input};
          --ink-soft: {ink_soft};
          --danger: {danger};
          --success: {success};
          --warning: {warning};
          --focus: {focus};
          --primary-text: {primary_text};
          --display: "Newsreader", Georgia, serif;
          --body: ui-serif, Georgia, "Times New Roman", serif;
          --sans: ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
          --mono: "IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, monospace;
          --radius: 8px;
          --radius-sm: 6px;
          --shadow: 0 20px 70px rgba(20, 18, 15, {shadow_alpha});
          --ease: cubic-bezier(0.22, 1, 0.36, 1);
        }}
        .stApp {{
          background: radial-gradient(circle at 50% 0%, {hero_glow}, transparent 34rem), var(--paper);
          color: var(--ink);
          font-family: var(--sans);
        }}
        [data-testid="stHeader"] {{ background: transparent !important; }}
        [data-testid="stToolbar"], [data-testid="stDecoration"], [data-testid="stStatusWidget"], #MainMenu, footer {{
          visibility: hidden;
          height: 0;
          min-height: 0;
        }}
        [data-testid="stExpandSidebarButton"], [data-testid="collapsedControl"] {{
          visibility: visible !important;
          display: flex !important;
          align-items: center;
          justify-content: center;
          position: fixed !important;
          top: 0.85rem !important;
          left: 0.85rem !important;
          z-index: 1000001 !important;
          width: 2.35rem;
          height: 2.35rem;
          border: 1px solid var(--border) !important;
          border-radius: var(--radius-sm) !important;
          background: var(--surface-raised) !important;
          color: var(--ink) !important;
          box-shadow: var(--shadow) !important;
        }}
        [data-testid="stExpandSidebarButton"] button, [data-testid="collapsedControl"] button {{
          visibility: visible !important;
          color: var(--ink) !important;
        }}
        .block-container {{
          width: min(100%, 68rem);
          max-width: 68rem;
          padding: 2rem 2rem 7.5rem;
        }}
        [data-testid="stSidebar"] {{
          background: var(--surface);
          border-right: 1px solid var(--border);
        }}
        [data-testid="stSidebar"] [data-testid="stSidebarContent"] {{
          padding: 1.15rem 0.85rem 1.35rem;
        }}
        [data-testid="stSidebar"] label, [data-testid="stSidebar"] p, [data-testid="stSidebar"] .stCaptionContainer {{
          color: var(--muted);
          font-family: var(--sans);
          font-size: 0.78rem;
          line-height: 1.45;
        }}
        .gf-brand {{
          padding: 0.25rem 0.15rem 0.65rem;
          color: var(--ink);
          font-family: var(--display);
          font-size: 1.35rem;
          font-weight: 600;
          line-height: 1.02;
        }}
        .gf-brand small {{
          display: block;
          margin-top: 0.35rem;
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.61rem;
          font-weight: 500;
          letter-spacing: 0.12em;
          text-transform: uppercase;
        }}
        .gf-rail-label {{
          margin: 1.15rem 0 0.42rem;
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.62rem;
          font-weight: 600;
          letter-spacing: 0.12em;
          text-transform: uppercase;
        }}
        .gf-history-meta, .gf-setting-summary {{
          color: var(--muted);
          font-family: var(--sans);
          font-size: 0.76rem;
          line-height: 1.52;
        }}
        .gf-setting-summary {{
          margin: 0.55rem 0 0;
          padding: 0.62rem 0.7rem;
          border: 1px solid var(--border);
          border-radius: var(--radius-sm);
          background: var(--surface_soft);
        }}
        .gf-hero {{
          display: grid;
          gap: 1rem;
          padding: clamp(2.3rem, 8vh, 5.4rem) 0 1.35rem;
          justify-items: center;
          text-align: center;
        }}
        .gf-hero .kicker {{
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.7rem;
          font-weight: 600;
          letter-spacing: 0.14em;
          text-transform: uppercase;
        }}
        .gf-hero h1 {{
          max-width: 42rem;
          margin: 0;
          color: var(--ink);
          font-family: var(--display);
          font-size: clamp(2.25rem, 4.4vw, 4.1rem);
          font-weight: 500;
          letter-spacing: 0;
          line-height: 1.04;
        }}
        .gf-hero p {{
          max-width: 39rem;
          margin: 0;
          color: var(--muted);
          font-size: 1rem;
          line-height: 1.7;
        }}
        .gf-gradient {{
          width: 9rem;
          height: 2px;
          margin: 0.2rem 0;
          background: linear-gradient(90deg, var(--warm), var(--cool));
        }}
        .gf-chips {{
          display: flex;
          flex-wrap: wrap;
          justify-content: center;
          gap: 0.45rem;
          max-width: 42rem;
        }}
        .gf-chip {{
          padding: 0.34rem 0.7rem;
          border: 1px solid var(--border);
          border-radius: 999px;
          background: var(--surface);
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.63rem;
          font-weight: 500;
        }}
        .gf-banner {{
          margin: 0 0 1rem;
          padding: 0.72rem 0.85rem;
          border: 1px solid var(--border);
          border-radius: var(--radius);
          background: var(--surface);
          color: var(--muted);
          font-family: var(--sans);
          font-size: 0.84rem;
        }}
        .gf-about {{
          max-width: 46rem;
          padding-top: 2rem;
        }}
        .gf-top-nav {{
          display: flex;
          justify-content: flex-start;
          margin: 0 auto 1.35rem;
        }}
        .gf-backend-inline {{
          margin-top: 0.35rem;
          color: var(--muted);
          font-family: var(--sans);
          font-size: 0.76rem;
          line-height: 1.45;
        }}
        .gf-backend-inline b {{
          color: var(--success);
          font-weight: 600;
        }}
        [data-testid="stChatMessage"] {{
          gap: 0.8rem;
          padding: 0.45rem 0 1.1rem;
          background: transparent;
        }}
        [data-testid="stChatMessageAvatar"] {{
          width: 2rem;
          height: 2rem;
          border: 1px solid var(--border);
          background: var(--surface_soft);
          color: var(--ink);
          font-family: var(--display);
          font-size: 0.95rem;
        }}
        [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] p,
        [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] li {{
          color: var(--ink);
          font-family: var(--sans);
          font-size: 0.98rem;
          line-height: 1.72;
        }}
        [data-testid="stMarkdownContainer"] h1, [data-testid="stMarkdownContainer"] h2, [data-testid="stMarkdownContainer"] h3 {{
          color: var(--ink);
          font-family: var(--display);
          font-weight: 500;
          letter-spacing: 0;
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
          margin-bottom: 0.18rem;
          color: var(--muted);
          font-family: var(--mono);
          font-size: 0.61rem;
          font-weight: 600;
          letter-spacing: 0.12em;
          text-transform: uppercase;
        }}
        .gf-trace-line {{
          display: grid;
          grid-template-columns: minmax(5rem, 6.5rem) 1fr;
          gap: 0.7rem;
          padding: 0.22rem 0;
          color: var(--ink-soft);
          font-family: var(--mono);
          font-size: 0.74rem;
          line-height: 1.45;
        }}
        .gf-trace-line b {{
          color: var(--warm);
          font-weight: 600;
        }}
        .stButton > button, .stDownloadButton > button, .stFormSubmitButton > button {{
          min-height: 2.42rem;
          border: 1px solid var(--border) !important;
          border-radius: var(--radius-sm) !important;
          background: var(--surface) !important;
          color: var(--ink) !important;
          box-shadow: none !important;
          font-family: var(--sans) !important;
          font-size: 0.86rem !important;
          font-weight: 500 !important;
          letter-spacing: 0 !important;
          text-align: left;
          transition: background 0.18s var(--ease), border-color 0.18s var(--ease), color 0.18s var(--ease);
          white-space: normal;
        }}
        .stButton button:hover, .stDownloadButton > button:hover, .stFormSubmitButton > button:hover {{
          background: var(--surface_soft) !important;
          border-color: var(--focus) !important;
          color: var(--ink) !important;
        }}
        .stButton > button[kind="primary"], .stFormSubmitButton > button[kind="primary"] {{
          background: var(--warm) !important;
          border-color: var(--warm) !important;
          color: var(--primary-text) !important;
          text-align: center;
        }}
        .stButton > button:disabled, .stDownloadButton > button:disabled, .stFormSubmitButton > button:disabled {{
          opacity: 0.46;
          cursor: not-allowed;
        }}
        .stTextArea textarea, .stTextInput input, [data-baseweb="select"] > div, [data-baseweb="select"] div {{
          border-color: var(--border) !important;
          border-radius: var(--radius-sm) !important;
          background: var(--surface-input) !important;
          color: var(--ink) !important;
          box-shadow: none !important;
          font-family: var(--sans) !important;
        }}
        [data-baseweb="tag"] {{
          background: var(--surface_soft) !important;
          border: 1px solid var(--border) !important;
          border-radius: var(--radius-sm) !important;
          color: var(--ink) !important;
        }}
        [data-baseweb="tag"] span,
        [data-baseweb="tag"] svg {{
          color: var(--ink) !important;
          fill: var(--ink) !important;
        }}
        .gf-platform-grid {{
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 0.45rem;
          margin-top: 0.45rem;
        }}
        .gf-platform-chip {{
          display: flex;
          align-items: center;
          gap: 0.45rem;
          min-height: 2.35rem;
          padding: 0.46rem 0.62rem;
          border: 1px solid var(--border);
          border-radius: var(--radius-sm);
          background: var(--surface);
          color: var(--muted);
          font-family: var(--sans);
          font-size: 0.82rem;
        }}
        .gf-platform-chip.active {{
          border-color: var(--focus);
          background: var(--surface_soft);
          color: var(--ink);
        }}
        .gf-platform-dot {{
          width: 0.72rem;
          height: 0.72rem;
          border: 1px solid var(--border);
          border-radius: 999px;
          background: var(--surface-input);
        }}
        .gf-platform-chip.active .gf-platform-dot {{
          border-color: var(--focus);
          background: var(--focus);
          box-shadow: inset 0 0 0 2px var(--surface_soft);
        }}
        .stTextArea textarea {{
          min-height: 5.3rem !important;
          max-height: 14rem !important;
          line-height: 1.55 !important;
          resize: vertical !important;
        }}
        .stTextArea textarea::placeholder, .stTextInput input::placeholder {{
          color: var(--muted) !important;
          opacity: 0.9 !important;
        }}
        .stTextArea textarea:focus, .stTextInput input:focus {{
          border-color: var(--focus) !important;
          box-shadow: 0 0 0 2px color-mix(in srgb, var(--focus) 20%, transparent) !important;
        }}
        [data-testid="stForm"] {{
          position: sticky;
          bottom: 1rem;
          z-index: 20;
          padding: 0.58rem;
          border: 1px solid var(--border) !important;
          border-radius: var(--radius) !important;
          background: var(--surface-raised);
          box-shadow: var(--shadow) !important;
        }}
        [data-testid="stForm"] [data-testid="stHorizontalBlock"] {{
          align-items: end;
          gap: 0.55rem;
        }}
        [data-testid="stForm"] .stFormSubmitButton > button, [data-testid="stForm"] .stButton > button {{
          min-height: 5.3rem;
          text-align: center;
        }}
        [data-testid="stExpander"] {{
          border: 1px solid var(--border);
          border-radius: var(--radius-sm);
          background: var(--surface);
          box-shadow: none;
        }}
        .stAlert {{
          border: 1px solid var(--border);
          border-radius: var(--radius-sm);
          background: var(--surface);
          color: var(--ink);
        }}
        hr {{ border-color: var(--border); }}
        @media (max-width: 760px) {{
          .block-container {{ padding: 1.25rem 1rem 7rem; }}
          .gf-hero {{
            padding-top: 2.1rem;
            text-align: left;
            justify-items: start;
          }}
          .gf-hero h1 {{ font-size: 2.25rem; }}
          .gf-chips {{ justify-content: flex-start; }}
          [data-testid="stForm"] [data-testid="stHorizontalBlock"] {{
            flex-direction: column;
            align-items: stretch;
          }}
          [data-testid="stForm"] .stFormSubmitButton > button, [data-testid="stForm"] .stButton > button {{
            min-height: 2.65rem;
          }}
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )
    st.markdown(
        """
        <style>
        [data-testid="stButtonGroup"] button {
          border-color: var(--border) !important;
          background: var(--surface) !important;
          color: var(--ink) !important;
          box-shadow: none !important;
          font-family: var(--sans) !important;
          transition: none !important;
        }
        [data-testid="stButtonGroup"] button p,
        [data-testid="stButtonGroup"] button span {
          color: inherit !important;
        }
        [data-testid="stButtonGroup"] button:hover {
          border-color: var(--focus) !important;
          background: var(--surface_soft) !important;
          color: var(--ink) !important;
          box-shadow: none !important;
        }
        [data-testid="stButtonGroup"] button:hover * {
          color: inherit !important;
          fill: currentColor !important;
        }
        [data-testid="stButtonGroup"] button:active,
        [data-testid="stButtonGroup"] button:has(*:active),
        .stButton > button:active,
        .stButton > button:focus-visible,
        .stButton > button:has(*:active),
        .stDownloadButton > button:active,
        .stDownloadButton > button:focus-visible,
        .stDownloadButton > button:has(*:active),
        .stFormSubmitButton > button:active,
        .stFormSubmitButton > button:focus-visible {
          border-color: var(--warm) !important;
          background: var(--warm) !important;
          color: var(--primary-text) !important;
          box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--primary-text) 30%, transparent) !important;
          transform: translateY(1px);
          transition: none !important;
        }
        [data-testid="stButtonGroup"] button:active *,
        [data-testid="stButtonGroup"] button:has(*:active) *,
        .stButton > button:active *,
        .stButton > button:focus-visible *,
        .stButton > button:has(*:active) *,
        .stDownloadButton > button:active *,
        .stDownloadButton > button:focus-visible *,
        .stDownloadButton > button:has(*:active) *,
        .stFormSubmitButton > button:active *,
        .stFormSubmitButton > button:focus-visible * {
          color: var(--primary-text) !important;
          fill: var(--primary-text) !important;
        }
        [data-testid="stButtonGroup"] button:focus-visible {
          outline: 2px solid var(--focus) !important;
          outline-offset: 2px !important;
        }
        [data-testid="stButtonGroup"] button[aria-checked="true"],
        [data-testid="stButtonGroup"] button[aria-pressed="true"],
        [data-testid="stButtonGroup"] button[data-selected="true"],
        [data-testid="stButtonGroup"] button[aria-selected="true"] {
          border-color: var(--warm) !important;
          background: var(--warm) !important;
          color: var(--primary-text) !important;
          box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--primary-text) 30%, transparent) !important;
        }
        [data-testid="stButtonGroup"] button[aria-checked="true"] *,
        [data-testid="stButtonGroup"] button[aria-pressed="true"] *,
        [data-testid="stButtonGroup"] button[data-selected="true"] *,
        [data-testid="stButtonGroup"] button[aria-selected="true"] * {
          color: var(--primary-text) !important;
          fill: var(--primary-text) !important;
        }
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
    st.session_state.setdefault("appearance_dark_toggle", st.session_state["dark"])
    st.session_state.setdefault("shell_view", VIEW_CHAT)
    st.session_state.setdefault("composer_pending", "")
    st.session_state.setdefault("pending_auth", [])
    st.session_state.setdefault("pending_request", None)
    st.session_state.setdefault("auth_query", None)
    st.session_state.setdefault("active_run", None)
    st.session_state.setdefault("pending_turn", None)
    st.session_state.setdefault("pending_correlation", None)
    st.session_state.setdefault("confirm_delete_session", None)


def sync_dark_toggle() -> None:
    st.session_state["dark"] = bool(st.session_state.get("appearance_dark_toggle", False))


def preserve_dark_state() -> bool:
    dark = bool(st.session_state.get("dark", False))
    st.session_state["appearance_dark_toggle"] = dark
    return dark


def inject_button_state_overrides() -> None:
    st.markdown(
        """
<style>
div[data-testid="stButtonGroup"] button,
div[data-testid="stButtonGroup"] button[data-testid="stBaseButton-segmented_control"],
div[data-testid="stButtonGroup"] button[data-testid="stBaseButton-pills"] {
  border-color: var(--border) !important;
  background-color: var(--surface) !important;
  background: var(--surface) !important;
  color: var(--ink) !important;
  box-shadow: none !important;
  transition: none !important;
}
div[data-testid="stButtonGroup"] button *,
div[data-testid="stButtonGroup"] button p,
div[data-testid="stButtonGroup"] button span {
  color: inherit !important;
  fill: currentColor !important;
}
div[data-testid="stButtonGroup"] button:hover,
div[data-testid="stButtonGroup"] button[data-testid="stBaseButton-segmented_control"]:hover,
div[data-testid="stButtonGroup"] button[data-testid="stBaseButton-pills"]:hover,
div[data-testid="stButtonGroup"] button:active,
div[data-testid="stButtonGroup"] button:has(*:active) {
  border-color: var(--focus) !important;
  background-color: var(--surface_soft) !important;
  background: var(--surface_soft) !important;
  color: var(--ink) !important;
  box-shadow: none !important;
}
div[data-testid="stButtonGroup"] button[aria-checked="true"],
div[data-testid="stButtonGroup"] button[aria-pressed="true"],
div[data-testid="stButtonGroup"] button[aria-selected="true"],
div[data-testid="stButtonGroup"] button[data-selected="true"],
div[data-testid="stButtonGroup"] button[data-testid="stBaseButton-segmented_controlActive"],
div[data-testid="stButtonGroup"] button[data-testid="stBaseButton-pillsActive"] {
  border-color: var(--warm) !important;
  background-color: var(--warm) !important;
  background: var(--warm) !important;
  color: var(--primary-text) !important;
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--primary-text) 30%, transparent) !important;
        }
div[data-testid="stButtonGroup"] button[aria-checked="true"] *,
div[data-testid="stButtonGroup"] button[aria-pressed="true"] *,
div[data-testid="stButtonGroup"] button[aria-selected="true"] *,
div[data-testid="stButtonGroup"] button[data-selected="true"] *,
div[data-testid="stButtonGroup"] button[data-testid="stBaseButton-segmented_controlActive"] *,
div[data-testid="stButtonGroup"] button[data-testid="stBaseButton-pillsActive"] * {
  color: var(--primary-text) !important;
  fill: var(--primary-text) !important;
}
div[data-testid="stToggle"],
.st-key-appearance_dark_toggle {
  color: var(--ink) !important;
}
div[data-testid="stToggle"] label,
div[data-testid="stToggle"] [data-testid="stWidgetLabel"],
.st-key-appearance_dark_toggle label,
.st-key-appearance_dark_toggle [data-testid="stWidgetLabel"],
.st-key-appearance_dark_toggle p {
  color: var(--ink) !important;
  opacity: 1 !important;
}
div[data-testid="stToggle"] [role="switch"],
.st-key-appearance_dark_toggle [role="switch"] {
  border-color: var(--border) !important;
  background-color: var(--surface_soft) !important;
  box-shadow: none !important;
}
div[data-testid="stToggle"] [role="switch"][aria-checked="true"],
.st-key-appearance_dark_toggle [role="switch"][aria-checked="true"] {
  border-color: var(--warm) !important;
  background-color: var(--warm) !important;
}
div[data-testid="stToggle"] [role="switch"] *,
.st-key-appearance_dark_toggle [role="switch"] * {
  color: var(--ink) !important;
}
.st-key-appearance_dark_toggle [data-baseweb="checkbox"] > div:first-child {
  border-color: var(--border) !important;
  background-color: var(--surface_soft) !important;
  box-shadow: inset 0 0 0 1px var(--border) !important;
}
.st-key-appearance_dark_toggle [data-baseweb="checkbox"]:has(input[aria-checked="true"]) > div:first-child {
  border-color: var(--warm) !important;
  background-color: var(--warm) !important;
  box-shadow: inset 0 0 0 1px var(--warm) !important;
}
.st-key-appearance_dark_toggle [data-baseweb="checkbox"] > div:first-child > div {
  background-color: var(--surface) !important;
}
</style>
        """,
        unsafe_allow_html=True,
    )


def new_chat() -> None:
    dark = preserve_dark_state()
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
    st.session_state["dark"] = dark
    st.session_state["appearance_dark_toggle"] = dark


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
            f"RAG|{payload.get('topic_results', 0)} 证据 · {payload.get('report_results', 0)} 报告"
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
        and PendingTurnState(pending_turn["state"]) is PendingTurnState.DISCONNECTED_RETRYABLE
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
                job["turn"].get("topic_id") or workspace.get("topic_id") or job["topic_id"]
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
                "trace": [] if report.get("chitchat") else list(job.get("trace_lines") or []),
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
    dark = preserve_dark_state()
    if api_delete(f"/api/sessions/{session_id}"):
        st.toast("已删除会话", icon="🗑️")
        if session_id == st.session_state.get("session_id"):
            new_chat()
    st.session_state["confirm_delete_session"] = None
    st.session_state["dark"] = dark
    st.session_state["appearance_dark_toggle"] = dark


def export_transcript_markdown(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = ["# Green Flags 对话记录", ""]
    for msg in messages:
        role = "用户" if msg.get("role") == "user" else "绿旗助手"
        content = str(msg.get("content") or "").strip()
        if content:
            parts.extend([f"## {role}", "", content, ""])
    return "\n".join(parts).strip() + "\n"


def render_connection_banner() -> None:
    health = api_get("/api/health")
    ok = bool(health and health.get("status") == "ok")
    st.session_state["backend_ok"] = ok
    if ok:
        services = (health or {}).get("services") or {}
        redis = services.get("redis", "?")
        qdrant = services.get("qdrant", "?")
        st.markdown(
            f'<div class="gf-banner ok">后端已连接 · redis:{redis} · qdrant:{qdrant}</div>',
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            f'<div class="gf-banner warn">后端不可用 · 无法连接到 {BACKEND_URL}。'
            "请先运行后端服务后再开始实时检索。</div>",
            unsafe_allow_html=True,
        )


def render_backend_status_inline() -> None:
    health = api_get("/api/health")
    ok = bool(health and health.get("status") == "ok")
    st.session_state["backend_ok"] = ok
    if ok:
        services = (health or {}).get("services") or {}
        redis = services.get("redis", "?")
        qdrant = services.get("qdrant", "?")
        status = f"<b>已连接</b> · redis:{redis} · qdrant:{qdrant}"
    else:
        status = "不可用 · 请先启动后端服务"
    st.markdown(
        f'<div class="gf-backend-inline">后端 · {BACKEND_URL}<br>{status}</div>',
        unsafe_allow_html=True,
    )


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
            delete_session_action(sid)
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
    if "research_mode" not in st.session_state:
        st.session_state["research_mode"] = "标准调研"
    if hasattr(st, "segmented_control"):
        mode = st.segmented_control(
            "检索深度",
            mode_names,
            default=st.session_state["research_mode"],
            key="research_mode_segmented",
        )
        mode = mode or st.session_state["research_mode"]
    else:
        mode = st.radio(
            "检索深度",
            mode_names,
            index=mode_names.index(st.session_state["research_mode"]),
            horizontal=True,
            key="research_mode_radio",
        )
    st.session_state["research_mode"] = mode
    st.caption(RESEARCH_MODES[mode]["description"])
    resolved = render_platform_picker()
    cfg = RESEARCH_MODES[mode]
    platform_text = "、".join(PLATFORM_NAMES.get(code, code) for code in resolved)
    depth_hint = "多轮深挖" if cfg["deep_mode"] else f"{cfg['max_iterations']} 轮检索"
    st.markdown(
        f'<div class="gf-setting-summary">将在 {platform_text} 上做{mode}（{depth_hint}）。</div>',
        unsafe_allow_html=True,
    )
    return resolved, cfg["max_iterations"], cfg["deep_mode"]


def render_platform_picker() -> list[str]:
    st.markdown('<div class="gf-rail-label">检索平台</div>', unsafe_allow_html=True)
    default = st.session_state.get("research_platforms_selected") or ["xhs", "zhihu"]
    default = [code for code in default if code in PLATFORM_NAMES] or ["xhs", "zhihu"]

    if hasattr(st, "pills"):
        selected = st.pills(
            "检索平台",
            options=list(PLATFORM_NAMES),
            default=default,
            format_func=lambda code: PLATFORM_NAMES.get(code, code),
            selection_mode="multi",
            key="research_platforms_pills",
            label_visibility="collapsed",
        )
        resolved = list(selected or default)
    else:
        st.markdown('<div class="gf-platform-grid">', unsafe_allow_html=True)
        resolved = []
        cols = st.columns(2)
        for idx, code in enumerate(PLATFORM_NAMES):
            with cols[idx % 2]:
                checked = st.checkbox(
                    PLATFORM_NAMES[code],
                    value=code in default,
                    key=f"platform_choice_{code}",
                )
            if checked:
                resolved.append(code)
        st.markdown("</div>", unsafe_allow_html=True)

    resolved = resolved or ["xhs"]
    st.session_state["research_platforms_selected"] = resolved
    platform_text = "、".join(PLATFORM_NAMES.get(code, code) for code in resolved)
    st.caption(f"将检索：{platform_text}")
    return resolved


def _legacy_render_sidebar(run_active: bool) -> tuple[list[str], int, bool]:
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


def _legacy_render_home() -> None:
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


def _legacy_render_transcript() -> None:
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
                        resp = httpx.post(f"{BACKEND_URL}/api/auth/login/{platform}", timeout=700)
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
                st.markdown(
                    '<div class="gf-trace-line"><b>START</b><span>正在连接…</span></div>',
                    unsafe_allow_html=True,
                )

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


def _legacy_main() -> None:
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


def _previous_render_sidebar(run_active: bool) -> tuple[str, list[str], int, bool]:
    with st.sidebar:
        st.markdown(
            '<div class="gf-brand">绿旗助手<small>Green Flags · 避雷研究</small></div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="gf-rail-label">导航</div>', unsafe_allow_html=True)
        view = st.radio(
            "导航",
            list(SHELL_VIEWS),
            key="shell_view",
            horizontal=True,
            label_visibility="collapsed",
            disabled=run_active,
        )

        platforms: list[str] = ["xhs", "zhihu"]
        max_iter = 2
        deep_mode = False

        if view == VIEW_CHAT:
            if st.button(
                "＋ 新对话", use_container_width=True, key="new_chat", disabled=run_active
            ):
                new_chat()
                st.rerun()
            render_history_rail(st.session_state["session_id"], run_active)
            platforms, max_iter, deep_mode = render_research_settings()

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
            "导出 JSON",
            data=export_payload,
            file_name=f"{st.session_state.get('session_id', 'chat')}.json",
            mime="application/json",
            use_container_width=True,
            disabled=not messages,
        )
        st.download_button(
            "导出 Markdown",
            data=export_transcript_markdown(messages),
            file_name=f"{st.session_state.get('session_id', 'chat')}.md",
            mime="text/markdown",
            use_container_width=True,
            disabled=not messages,
        )

        st.markdown('<div class="gf-rail-label">外观</div>', unsafe_allow_html=True)
        st.toggle("深色模式", key="dark")
        st.write("")
        st.caption(f"后端 · {BACKEND_URL}")

    return view, platforms, max_iter, deep_mode


def render_home() -> None:
    chips = "".join(f'<span class="gf-chip">{chip}</span>' for chip in CAPABILITY_CHIPS)
    st.markdown(
        f"""
        <div class="gf-hero">
          <div class="kicker">Multi-agent · Chinese UGC research</div>
          <h1>先聊清楚，再深挖任何一个避雷点。</h1>
          <p>输入一个真实决策场景，Green Flags 会跨中文 UGC 平台检索评论、过滤推广、沉淀证据，并输出可追溯的避雷报告。</p>
          <div class="gf-gradient"></div>
          <div class="gf-chips">{chips}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    cols = st.columns(2)
    for idx, category in enumerate(EXAMPLE_CATEGORIES):
        with cols[idx % 2]:
            st.markdown(
                f'<div class="gf-rail-label">{category["label"]}</div>', unsafe_allow_html=True
            )
            for jdx, example in enumerate(category["examples"]):
                if st.button(
                    f"{example['title']}\n{example['desc']}",
                    key=f"cat-ex-{idx}-{jdx}",
                    use_container_width=True,
                ):
                    st.session_state["composer_pending"] = example["prompt"]
                    st.rerun()


def render_transcript() -> None:
    messages = st.session_state["messages"]
    for idx, msg in enumerate(messages):
        role = msg["role"]
        avatar = USER_AVATAR if role == "user" else AGENT_AVATAR
        label = "YOU" if role == "user" else "GREEN FLAGS"
        is_last = idx == len(messages) - 1
        with st.chat_message(role, avatar=avatar):
            st.markdown(f'<div class="gf-role">{label}</div>', unsafe_allow_html=True)
            st.markdown(msg["content"])
            if role == "assistant":
                trace = msg.get("trace") or []
                if trace:
                    with st.expander("Agent trace", expanded=False):
                        for line in trace:
                            render_trace_line(
                                line, lambda html: st.markdown(html, unsafe_allow_html=True)
                            )
            action_cols = st.columns([0.25, 0.25, 0.25, 0.25])
            with action_cols[0]:
                st.download_button(
                    "复制导出",
                    data=msg["content"],
                    file_name=f"message-{idx + 1}.md",
                    mime="text/markdown",
                    key=f"copy-{idx}",
                    use_container_width=True,
                )
            if msg.get("downloadable"):
                with action_cols[1]:
                    st.download_button(
                        "下载报告",
                        data=msg["content"],
                        file_name="green-flags-report.md",
                        mime="text/markdown",
                        key=f"dl-{idx}",
                        use_container_width=True,
                    )
            if role == "user" and is_last and not st.session_state.get("active_run"):
                with action_cols[2]:
                    if st.button("编辑重发", key=f"edit-{idx}", use_container_width=True):
                        st.session_state["composer_pending"] = msg["content"]
                        st.session_state["messages"].pop(idx)
                        st.rerun()
            if (
                msg.get("retryable")
                and msg.get("query")
                and is_last
                and not st.session_state.get("active_run")
            ):
                with action_cols[3]:
                    if st.button("重试", key=f"retry-{idx}", use_container_width=True):
                        st.session_state["composer_pending"] = msg["query"]
                        st.session_state["messages"].pop(idx)
                        if (
                            st.session_state["messages"]
                            and st.session_state["messages"][-1].get("role") == "user"
                        ):
                            st.session_state["messages"].pop()
                        st.rerun()


def render_follow_ups(run_active: bool) -> None:
    messages = st.session_state.get("messages") or []
    if run_active or not messages:
        return
    last = messages[-1]
    if last.get("role") != "assistant" or not last.get("downloadable"):
        return
    st.markdown('<div class="gf-rail-label">继续追问</div>', unsafe_allow_html=True)
    cols = st.columns(2)
    for idx, prompt in enumerate(FOLLOW_UP_PROMPTS):
        with cols[idx % 2]:
            if st.button(prompt, key=f"followup-{idx}", use_container_width=True):
                st.session_state["composer_pending"] = prompt
                st.rerun()


def render_reports_view() -> None:
    st.markdown('<div class="gf-about">', unsafe_allow_html=True)
    st.markdown("## 研究报告")
    st.caption("从历史会话中打开已生成的避雷报告。")
    data = api_get("/api/sessions") or {}
    sessions = data.get("sessions", []) if isinstance(data, dict) else []
    if not sessions:
        st.info("还没有可回看的会话。先在「对话」里完成一次研究。")
        st.markdown("</div>", unsafe_allow_html=True)
        return
    for item in sessions:
        sid = item["session_id"]
        title = item.get("title") or "未命名主题"
        count = item.get("message_count", 0)
        col_a, col_b = st.columns([0.78, 0.22])
        with col_a:
            st.markdown(f"**{title}**")
            st.caption(f"{count} 条消息 · 更新于 {str(item.get('updated_at') or '')[:19]}")
        with col_b:
            if st.button("打开", key=f"open-report-{sid}", use_container_width=True):
                load_session(sid)
                st.session_state["shell_view"] = VIEW_CHAT
                st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)


def render_about_view() -> None:
    st.markdown(
        """
        <div class="gf-about">
          <p class="gf-rail-label">About</p>
          <h1>Green Flags 是一个本地运行的中文 UGC 避雷研究助手。</h1>
          <p>它把一个模糊问题拆成搜索计划，调用平台抓取工具收集帖子与评论，过滤推广和重复内容，再把结论绑定到引用证据上。</p>
          <p>当前前端遵循项目文档里的约束：中文优先、展示智能体思考轨迹、报告必须保留引用、演示默认本地运行。</p>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_composer(run_active: bool) -> str | None:
    pending = st.session_state.pop("pending_prompt", None)
    if pending:
        st.session_state["composer_pending"] = pending
    default = st.session_state.pop("composer_pending", "")
    with st.form("composer", clear_on_submit=True):
        text_col, action_col = st.columns([0.86, 0.14])
        with text_col:
            draft = st.text_area(
                "向绿旗助手提问",
                value=default,
                placeholder="例如：我想避雷办理日本旅游签证，重点看材料、拒签原因和中介套路…",
                key="composer_input",
                height=112,
                label_visibility="collapsed",
                disabled=run_active,
            )
        with action_col:
            submitted = st.form_submit_button(
                "暂停" if run_active else "发送",
                type="primary",
                use_container_width=True,
            )
    if submitted and run_active:
        request_run_pause()
        st.rerun()
    if submitted:
        return (draft or "").strip()
    return None


def render_top_nav(run_active: bool) -> str:
    nav_col, theme_col = st.columns([0.78, 0.22], vertical_alignment="top")
    with nav_col:
        st.markdown('<div class="gf-top-nav">', unsafe_allow_html=True)
        if hasattr(st, "segmented_control"):
            view = st.segmented_control(
                "导航",
                list(SHELL_VIEWS),
                default=st.session_state.get("shell_view", VIEW_CHAT),
                key="shell_view_segmented",
                label_visibility="collapsed",
                disabled=run_active,
            )
            view = view or st.session_state.get("shell_view", VIEW_CHAT)
        else:
            view = st.radio(
                "导航",
                list(SHELL_VIEWS),
                key="shell_view_radio",
                horizontal=True,
                label_visibility="collapsed",
                disabled=run_active,
            )
        st.markdown("</div>", unsafe_allow_html=True)
    with theme_col:
        st.toggle("深色模式", key="appearance_dark_toggle", on_change=sync_dark_toggle)
    st.session_state["shell_view"] = view
    return view


def render_sidebar(view: str, run_active: bool) -> tuple[list[str], int, bool]:
    if view != VIEW_CHAT:
        return ["xhs", "zhihu"], 2, False

    with st.sidebar:
        st.markdown(
            '<div class="gf-brand">绿旗助手<small>Green Flags · 避雷研究</small></div>',
            unsafe_allow_html=True,
        )
        render_backend_status_inline()
        st.write("")

        platforms: list[str] = ["xhs", "zhihu"]
        max_iter = 2
        deep_mode = False

        platforms, max_iter, deep_mode = render_research_settings()

        if st.button("＋ 新对话", use_container_width=True, key="new_chat", disabled=run_active):
            new_chat()
            st.rerun()
        render_history_rail(st.session_state["session_id"], run_active)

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
            "导出 JSON",
            data=export_payload,
            file_name=f"{st.session_state.get('session_id', 'chat')}.json",
            mime="application/json",
            use_container_width=True,
            disabled=not messages,
        )
        st.download_button(
            "导出 Markdown",
            data=export_transcript_markdown(messages),
            file_name=f"{st.session_state.get('session_id', 'chat')}.md",
            mime="text/markdown",
            use_container_width=True,
            disabled=not messages,
        )
        inject_button_state_overrides()

    return platforms, max_iter, deep_mode


def main() -> None:
    init_state()
    inject_design_system(st.session_state["dark"])

    job = st.session_state.get("active_run")
    run_active = bool(job) and not job.get("finished")

    view = render_top_nav(run_active)
    platforms, max_iter, deep_mode = render_sidebar(view, run_active)

    if view == VIEW_REPORTS:
        render_reports_view()
        return
    if view == VIEW_ABOUT:
        render_about_view()
        return

    has_history = bool(st.session_state["messages"]) or st.session_state.get("active_run")
    if has_history:
        render_transcript()
    else:
        render_home()

    render_auth_panel()
    if st.session_state.get("active_run"):
        render_active_run()

    render_follow_ups(run_active)
    query = render_composer(run_active)
    if query and not run_active:
        start_chat_run(query, platforms, max_iter, deep_mode)
        st.rerun()
    inject_button_state_overrides()


if __name__ == "__main__":
    main()
