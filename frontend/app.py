"""
Green Flags Agent — Streamlit UI (Phase 1)

A lightweight chat interface that:
- Accepts a Chinese query
- Streams agent thinking steps as they happen
- Renders the final structured report with citations
"""

from __future__ import annotations

import json
import os
import time

import httpx
import streamlit as st

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000")

st.set_page_config(
    page_title="绿旗助手 Green Flags Agent",
    page_icon="🚩",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Sidebar ────────────────────────────────────────────────────────────────────

with st.sidebar:
    st.title("🚩 绿旗助手")
    st.caption("Multi-Agent Chinese UGC Pitfall Researcher")
    st.divider()

    platforms = st.multiselect(
        "Platforms",
        options=["xhs", "zhihu", "tieba", "bilibili"],
        default=["xhs", "zhihu"],
        help="Which platforms to search",
    )
    deep_mode = st.toggle("Deep mode (slower, more posts)", value=False)
    max_iter = st.slider("Max reflection iterations", min_value=1, max_value=3, value=2)

    st.divider()
    st.caption("⚠️ Non-commercial use only. See README for legal disclaimer.")

    # Health check
    if st.button("Check backend health"):
        try:
            resp = httpx.get(f"{BACKEND_URL}/api/health", timeout=5)
            data = resp.json()
            st.json(data)
        except Exception as e:
            st.error(f"Backend unreachable: {e}")

# ── Main ───────────────────────────────────────────────────────────────────────

st.title("绿旗助手 — Green Flags Agent")
st.caption("输入你想避雷的主题，AI 自动搜索小红书、知乎等平台，生成结构化避雷报告")

# Query input
query = st.text_input(
    "你想避雷什么？",
    placeholder="例：我想避雷办理日本签证 / 避雷上海医美 / 北京租房踩坑",
    max_chars=200,
)

col1, col2 = st.columns([1, 5])
with col1:
    run_btn = st.button("开始搜索 🔍", type="primary", disabled=not query)

# ── Result area ────────────────────────────────────────────────────────────────

if run_btn and query:
    st.divider()

    # Thinking trace — collapsible
    with st.expander("🧠 Agent 思考过程", expanded=True):
        trace_container = st.empty()
        trace_lines: list[str] = []

    report_container = st.container()

    payload = {
        "query": query,
        "options": {
            "platforms": platforms,
            "max_iterations": max_iter,
            "deep_mode": deep_mode,
        },
    }

    final_report: dict | None = None
    start_time = time.time()

    try:
        with httpx.Client(timeout=120) as client:
            with client.stream("POST", f"{BACKEND_URL}/api/chat", json=payload) as response:
                response.raise_for_status()

                for line in response.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    raw = line[6:]
                    if raw == "[DONE]":
                        break

                    try:
                        event = json.loads(raw)
                    except json.JSONDecodeError:
                        continue

                    etype = event.get("type", "")
                    payload_data = event.get("payload", {})

                    # Update trace display
                    if etype == "agent_start":
                        agent = payload_data.get("name", "")
                        icons = {
                            "clarifier": "❓",
                            "planner": "📋",
                            "searcher": "🔍",
                            "filter": "🧹",
                            "synthesizer": "✍️",
                            "reflector": "🪞",
                        }
                        icon = icons.get(agent, "⚙️")
                        trace_lines.append(f"{icon} **{agent.capitalize()}** is running...")
                        trace_container.markdown("\n\n".join(trace_lines))

                    elif etype == "clarification":
                        score = payload_data.get("specificity_score", 0)
                        missing = payload_data.get("missing_dimensions", [])
                        if missing:
                            trace_lines.append(f"   → Specificity: {score:.2f}; missing: {', '.join(missing[:4])}")
                        else:
                            trace_lines.append(f"   → Specificity: {score:.2f}; enough context")
                        trace_container.markdown("\n\n".join(trace_lines))

                    elif etype == "plan":
                        kgs = payload_data.get("keyword_groups", [])
                        keywords_flat = [kw for kg in kgs for kw in kg.get("keywords", [])]
                        trace_lines.append(f"   → Keywords: {', '.join(keywords_flat[:6])}")
                        trace_container.markdown("\n\n".join(trace_lines))

                    elif etype == "tool_result":
                        posts = payload_data.get("posts", 0)
                        comments = payload_data.get("comments", 0)
                        trace_lines.append(f"   → Found {posts} posts, {comments} comments")
                        trace_container.markdown("\n\n".join(trace_lines))

                    elif etype == "reflection":
                        score = payload_data.get("score", 0)
                        sufficient = payload_data.get("is_sufficient", True)
                        status = "✅ Sufficient" if sufficient else "🔄 Looping (gaps found)"
                        trace_lines.append(f"   → Reflection score: {score:.2f} — {status}")
                        trace_container.markdown("\n\n".join(trace_lines))

                    elif etype == "final_report":
                        final_report = payload_data

    except Exception as exc:
        st.error(f"Error: {exc}")

    elapsed = time.time() - start_time
    st.caption(f"Completed in {elapsed:.1f}s")

    # ── Render report ──────────────────────────────────────────────────────────
    if final_report:
        with report_container:
            st.divider()
            markdown_report = final_report.get("markdown")
            if markdown_report:
                st.download_button(
                    "Download Markdown report",
                    data=markdown_report,
                    file_name="green-flags-report.md",
                    mime="text/markdown",
                )
                audit_path = final_report.get("audit", {}).get("markdown_path")
                if audit_path:
                    st.caption(f"Audit copy: {audit_path}")
                st.markdown(markdown_report)
            else:
                st.header(final_report.get("title", "Report"))
                st.info(final_report.get("summary", ""))
                st.caption(f"Based on {final_report.get('sources_used', 0)} sources")
    else:
        st.warning("No report generated. Check backend logs.")
