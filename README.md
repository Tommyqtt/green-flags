# Green Flags 绿旗助手

> **A Multi-Agent AI system for cross-platform Chinese UGC research, powered by LangGraph & MCP.**

[![CI](https://github.com/your-username/green-flags/actions/workflows/ci.yml/badge.svg)](https://github.com/your-username/green-flags/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![MCP Compatible](https://img.shields.io/badge/MCP-Compatible-green.svg)](https://modelcontextprotocol.io)

---

> ⚠️ **Disclaimer**
> This is a **NON-COMMERCIAL educational project**. It depends on
> [MediaCrawler](https://github.com/NanmiCoder/MediaCrawler), licensed for learning/research only. You must:
> - Run on your own machine (no public hosting)
> - Respect each platform's Terms of Service
> - Not store or redistribute crawled content
> - Use at your own legal risk

---

## What it does

Mainstream LLMs (ChatGPT, Perplexity) have weak coverage on Chinese UGC platforms. When you type
`"我想避雷办理日本签证"`, Green Flags Agent:

1. **Plans** — decomposes your query into semantic angles and Chinese search keywords
2. **Searches** — crawls Xiaohongshu, Zhihu, and Tieba posts **and their comments** (the real signal)
3. **Filters** — removes promotional / spam content via an LLM classifier
4. **Synthesizes** — produces a well-designed Markdown report with evidence stats, risk tables, verbatim citations, and source links
5. **Remembers locally** — saves the session, topic, short evidence excerpts, and reports so follow-up questions can deepen the same 避雷 idea
6. **Reflects** — self-evaluates coverage and loops back if the report is incomplete

## Demo

<!-- TODO: replace with actual gif once Phase 4 is complete -->
*Demo GIF coming in Phase 4.*

## Architecture

```
User Query
   │
[Research Workspace] → session/topic context + prior evidence
   │
[Planner] → search plan (keywords × platforms)
   │
[Searcher] (parallel MCP calls) → posts + comments
   │
[Filter] → removes ads / spam
   │
[Synthesizer] → structured report data
   │
[Reflector] → sufficient? → loop back to Planner : render final
   │
[Workspace + Markdown Renderer] → local evidence snapshot + final .md report
```

Full architecture doc: [`docs/architecture.md`](docs/architecture.md)

## Tech Stack

| Layer | Choice |
|---|---|
| Agent framework | LangGraph |
| LLM routing | LiteLLM (DeepSeek / Anthropic) |
| Backend | FastAPI + Uvicorn |
| Frontend (Phase 1) | Streamlit |
| Frontend (Phase 4) | Next.js 14 + Vercel AI SDK |
| MCP server | FastMCP |
| Crawler | MediaCrawler (Playwright) |
| Cache | Redis 7 |
| Workspace DB | SQLite |
| Vector DB | Qdrant |
| Tracing | LangSmith + OpenTelemetry |

## Quickstart

**New here?** Start with the step-by-step setup guide: [`docs/phase-0-environment.md`](docs/phase-0-environment.md) (Phase 0 — tools, Docker, API keys, smoke tests).

### Prerequisites

- Python 3.11+
- [uv](https://docs.astral.sh/uv/) package manager
- Docker + Docker Compose
- Playwright (`playwright install chromium`) — Phase 1+
- MediaCrawler cookies configured (see [`docs/mediacrawler-setup.md`](docs/mediacrawler-setup.md)) — Phase 1+

### 1. Clone

```bash
git clone --recurse-submodules https://github.com/your-username/green-flags.git
cd green-flags
```

If you still have an older checkout named `Green Flags` (with a space), rename it so tools and paths stay predictable:

```bash
mv "~/Desktop/Green Flags" ~/Desktop/green-flags
```

Then reopen the `green-flags` folder in your editor.

If `uv run` warns that `VIRTUAL_ENV` points at `.../Green Flags/.venv`, your shell still has the old venv active. Fix the current terminal:

```bash
deactivate 2>/dev/null || true
unset VIRTUAL_ENV
cd ~/Desktop/green-flags
source .venv/bin/activate   # optional; uv run works without this
```

### 2. Configure

```bash
cp .env.example .env
# Edit .env — at minimum set DEEPSEEK_API_KEY
```

### 3. Start services

```bash
docker compose up -d redis qdrant
```

### 4. Install backend

```bash
cd backend
uv sync
```

### 5. Run (CLI)

```bash
uv run python -m greenflags ask "我想避雷办理日本签证"
```

Before a live crawl, Green Flags actively validates each requested platform
session. Inspect or refresh login state manually with:

```bash
uv run python -m greenflags auth status --platforms xhs,zhihu,tieba,weibo
uv run python -m greenflags auth login weibo
```

To save the final report as a Markdown file:

```bash
uv run python -m greenflags ask "我想避雷办理日本签证" --output-md reports/jp-visa.md
```

Every delivered report is also audit-stored automatically under `REPORT_AUDIT_DIR`
(`./data/reports` by default) as a Markdown file plus a JSON sidecar.
API chat turns are also stored in the local research workspace (`WORKSPACE_DB_PATH`,
default `./data/greenflags-workspace.sqlite3`). By default the workspace keeps
metadata plus short excerpts for follow-up context, not full raw crawled content.

### 6. Run (Streamlit UI)

```bash
cd frontend
uv run streamlit run app.py
```

## Development Roadmap

- [x] Phase 0 — Spec & repo scaffold ([setup guide](docs/phase-0-environment.md))
- [x] Phase 1 — MVP: end-to-end CLI on XHS ([guide](docs/phase-1-mvp.md)) (Weeks 1-2)
- [ ] Phase 2 — MCP server extraction ([guide](docs/phase-2-engineering.md)) (Weeks 3-5)
- [ ] Phase 3 — Multi-agent + eval ([guide](docs/phase-3-quality.md)) (Weeks 6-8)
- [ ] Phase 4 — Next.js frontend ([guide](docs/phase-4-frontend.md)) (Weeks 9-10)
- [ ] Phase 5 — Launch & blog posts ([guide](docs/phase-5-launch.md)) (Weeks 11-12)

See [`docs/architecture.md`](docs/architecture.md) for the full spec.
The original (pre-rename) design spec is preserved in [`AvoidPit-Agent-SPEC.md`](AvoidPit-Agent-SPEC.md).

## License

Your code: [Apache-2.0](LICENSE)  
MediaCrawler dependency: non-commercial research only — see [NOTICE](NOTICE)
