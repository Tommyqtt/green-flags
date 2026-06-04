# Phase 0 — Environment Setup Guide

> **Goal:** Your machine can run the Green Flags stack locally, call DeepSeek once, and you can explain how the system fits together — without writing product features yet.  
> **Time:** 1–2 days (first time)  
> **You do:** ~100% of the commands below. Use AI only to explain errors, not to skip steps.

---

## What Phase 0 Is (and Is Not)


| Phase 0 includes                    | Phase 0 does **not** include               |
| ----------------------------------- | ------------------------------------------ |
| Install tools (Python, uv, Docker)  | MediaCrawler login (that's Phase 1)        |
| Configure `.env` with API keys      | Wiring the MCP adapter                     |
| Start Redis + Qdrant                | End-to-end query → report                  |
| Install backend + mcp-server deps   | Filter / Reflector agents                  |
| Run unit tests + one LLM smoke test | Streamlit or full docker-compose app stack |


Phase 0 ends when you have a **verified dev environment** and a **mental model** of the architecture.

---

## Prerequisites Checklist

Before you start, confirm you have:

- macOS (you're on darwin) with admin access to install tools
- ~10 GB free disk (Docker images + Playwright later)
- A [DeepSeek](https://platform.deepseek.com/) API key (required for development)
- Optional: [Anthropic](https://console.anthropic.com/) key (demos only, later)
- Optional: [LangSmith](https://smith.langchain.com/) key (tracing, recommended)
- Git (repo already initialized at project root)

---

## Step 1 — Install Core Tools

### 1.1 Python 3.11+

Check:

```bash
python3 --version
# Should print 3.11.x or 3.12.x
```

If missing or too old, install via Homebrew:

```bash
brew install python@3.11
```

**Learn:** Green Flags uses 3.11+ because LangGraph and Pydantic v2 expect modern typing. The backend does not pin a single patch version — 3.11 or 3.12 is fine.

### 1.2 uv (package manager)

[uv](https://docs.astral.sh/uv/) installs dependencies fast and manages the monorepo workspace (`backend` + `mcp-server`).

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
# Restart your terminal, then:
uv --version
```

**Learn:** `uv sync` reads `pyproject.toml` and creates a virtualenv. You rarely need to `pip install` manually in this project.

### 1.3 Docker Desktop

Download: [https://www.docker.com/products/docker-desktop/](https://www.docker.com/products/docker-desktop/)

Verify: 

```bash
docker --version
docker compose version
```

**Learn:** Phase 0 only needs **Redis** and **Qdrant** in Docker. You do not need to build `backend` / `frontend` images yet.

### 1.4 Optional but useful

```bash
# Redis CLI (to ping Redis from host)
brew install redis

# HTTP client for API checks
brew install curl
```

---

## Step 2 — Project Layout (Read Once)

Open the repo root (`green-flags/`) and skim these paths:

```
green-flags/
├── .env.example          ← copy to .env (secrets)
├── docker-compose.yml    ← Redis, Qdrant (+ full stack later)
├── pyproject.toml        ← workspace root (ruff, pytest, mypy)
├── backend/              ← FastAPI + LangGraph agents (main code)
├── mcp-server/           ← MCP tools over MediaCrawler (Phase 1+)
├── frontend/             ← Streamlit UI (Phase 1+)
├── docs/                 ← guides (you are here)
├── data/                 ← local DB, cookies, playwright (gitignored)
├── third_party/          ← MediaCrawler submodule (Phase 1)
└── AvoidPit-Agent-SPEC.md  ← original spec (historical reference)
```

**Exercise (5 min):** On paper, draw: `User → frontend → backend → mcp-server → MediaCrawler`. Label what each box does in one sentence.

---

## Step 3 — Configure Environment Variables

From the repo root:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path   # adjust if your path differs
cp .env.example .env
```

Edit `.env` with your editor. **Minimum for Phase 0:**

```bash
DEEPSEEK_API_KEY=sk-...your-key...

# Optional now, useful soon:
LANGSMITH_API_KEY=lsv2_...
LANGSMITH_PROJECT=green-flags
LANGSMITH_TRACING=true
```

Leave empty for now (Phase 1+):

- `MEDIACRAWLER_*_COOKIE` — MediaCrawler setup
- `ANTHROPIC_API_KEY` — demo runs only

**Security habits:**

- Never commit `.env` (already in `.gitignore`)
- Never paste API keys into chat logs or screenshots

**Learn:** `backend/src/greenflags/config.py` loads these via Pydantic Settings. Model names like `LLM_PLANNER_MODEL=deepseek/deepseek-chat` are [LiteLLM](https://docs.litellm.ai/docs/providers) provider strings.

---

## Step 4 — Start Infrastructure (Redis + Qdrant Only)

Phase 0 runs **only** the data services, not the full app stack:

```bash
docker compose up -d redis qdrant
```

Wait ~10 seconds, then verify:

```bash
# Redis
docker compose ps redis
redis-cli -u redis://localhost:6379 ping
# Expected: PONG

# Qdrant
curl -s http://localhost:6333/healthz
# Expected: HTTP 200 (or empty body with ok status)
```

Open in browser (optional): [http://localhost:6333/dashboard](http://localhost:6333/dashboard) — Qdrant UI.

**Learn:**


| Service | Port | Role in Green Flags                                 |
| ------- | ---- | --------------------------------------------------- |
| Redis   | 6379 | Cache identical queries (24h TTL); used in Phase 2+ |
| Qdrant  | 6333 | Vector DB for comment dedup; used in Phase 3+       |


You won't use Qdrant in Phase 0 code paths — starting it now avoids surprises later.

### Stop services when done for the day

```bash
docker compose stop redis qdrant
```

---

## Step 5 — Install Python Dependencies

The repo is a **uv workspace** with two packages: `backend` and `mcp-server`.

### 5.1 Workspace dev tools (lint / test)

From repo root:

```bash
uv sync --all-packages --group dev
```

This installs ruff, mypy, pytest at the workspace level.

### 5.2 Backend package

```bash
uv sync --package greenflags-backend
```

### 5.3 MCP server package (optional in Phase 0, recommended)

```bash
uv sync --package media-crawler-mcp
```

**Learn:** `--package <name>` matches `name` in each subfolder's `pyproject.toml` (`greenflags-backend`, `media-crawler-mcp`).

### 5.4 Confirm import works

```bash
uv run python -c "from greenflags.config import get_settings; s = get_settings(); print(s.llm_planner_model)"
```

Expected output: `deepseek/deepseek-chat`

If this fails, read the traceback — usually missing `.env` is fine (defaults apply), but a broken `uv sync` means fix installs before continuing.

---

## Step 6 — Run Tests (Sanity Check)

Phase 0 tests don't need Redis or API keys for the included unit tests:

```bash
# From repo root
uv run pytest backend/tests/unit -v
```

Expected: tests in `test_schemas.py` and `test_filter.py` pass.

MCP server tests (adapter stubs):

```bash
uv run pytest mcp-server/tests -v
```

**Learn:** These tests validate Pydantic models and heuristic filter logic — not the full agent pipeline.

### Optional: lint

```bash
uv run ruff check backend/src/greenflags mcp-server/src/media_crawler_mcp
```

Fix any issues you understand; ask AI to *explain* unfamiliar ruff rules, then fix yourself.

---

## Step 7 — DeepSeek Smoke Test (You Must See a Real Reply)

This proves LiteLLM + your API key work **before** you touch agents.

Create a temporary script (delete after Phase 0):

```bash
cat > /tmp/gf_smoke_test.py << 'EOF'
import asyncio
import os
from dotenv import load_dotenv

load_dotenv(Path("~/Desktop/green-flags/.env").expanduser())  # adjust path

from greenflags.llm.factory import get_llm

async def main():
    llm = get_llm("deepseek/deepseek-chat")
    resp = await llm.ainvoke([
        {"role": "user", "content": "What is Docker?"}
    ])
    print(resp.content)

asyncio.run(main())
EOF

cd ~/Desktop/green-flags/backend
uv run python /tmp/gf_smoke_test.py
rm /tmp/gf_smoke_test.py
```

**Success:** One Chinese (or bilingual) sentence about LangGraph printed to terminal.

**Common failures:**


| Error                             | What to do                                                                   |
| --------------------------------- | ---------------------------------------------------------------------------- |
| `AuthenticationError` / 401       | Check `DEEPSEEK_API_KEY` in `.env`, no extra quotes/spaces                   |
| `ModuleNotFoundError: greenflags` | Run from `backend/` with `uv run`, or `uv sync --package greenflags-backend` |
| Rate limit                        | Wait and retry; check DeepSeek dashboard balance                             |


**Learn:** All agents call LLMs through `greenflags/llm/factory.py` → LiteLLM → provider API. Same path you'll use in Planner/Synthesizer.

---

## Step 8 — Optional: LangSmith Tracing

If you added `LANGSMITH_API_KEY`:

1. Create a project named `green-flags` in the LangSmith UI (or match `LANGSMITH_PROJECT` in `.env`).
2. Re-run the smoke test above.
3. Open [https://smith.langchain.com/](https://smith.langchain.com/) — you should see a trace.

**Learn:** Traces show token usage and latency per call — essential when you tune prompts in Phase 1+.

---

## Step 9 — Read the Architecture (Homework)

Spend **30–45 minutes** reading (don't code yet):


| Document                                                    | Focus on                               |
| ----------------------------------------------------------- | -------------------------------------- |
| `[docs/architecture.md](architecture.md)`                   | Data flow, 5 agents, why MCP           |
| `[AvoidPit-Agent-SPEC.md](../AvoidPit-Agent-SPEC.md)` §3–§8 | System diagram, agent specs, LangGraph |
| `[docs/mcp-server.md](mcp-server.md)`                       | Tool names you'll call in Phase 1      |
| `backend/src/greenflags/agents/graph.py`                    | Node order and reflection loop         |


**Written exercise (submit to yourself):**

1. What does the **Searcher** do that ChatGPT cannot?
2. Why fetch **comments**, not only posts?
3. What triggers a loop back to the **Planner**?
4. What is MCP, in one sentence?

---

## Step 10 — Dev Journal Start

Create `docs/dev-journal.md` (gitignored is optional; committing is fine for a portfolio):

```markdown
# Dev Journal — Green Flags

## Phase 0 — YYYY-MM-DD

### Environment
- Python version:
- uv version:
- Docker: yes/no

### What I ran
- [ ] redis ping
- [ ] qdrant health
- [ ] pytest unit
- [ ] DeepSeek smoke test

### Concepts I learned
- (fill in after each step)

### Blockers
- (errors + how I fixed them)

### Questions for later
- (things to research in Phase 1)
```

**Why:** Interviewers care that you debugged real issues, not that AI set up your machine.

---

## Phase 0 Exit Criteria

You are ready for **Phase 1** when all are true:

- `docker compose up -d redis qdrant` works; Redis returns `PONG`
- `uv sync --all-packages --group dev` completes without errors
- `uv run pytest backend/tests/unit -v` passes
- DeepSeek smoke test prints a real LLM response
- `.env` exists with `DEEPSEEK_API_KEY` set (never committed)
- You can explain the 5 agents and MCP layer without reading notes
- `docs/dev-journal.md` started with at least one entry

You do **not** need for Phase 0:

- MediaCrawler submodule
- Working `search_xhs`
- Backend server running (`uvicorn`)
- Streamlit UI

---

## What to Do Next (Phase 1 Preview)

1. Follow `[mediacrawler-setup.md](mediacrawler-setup.md)` — submodule + XHS login.
2. Implement `_raw_search` in `mcp-server/.../mediacrawler_adapter.py`.
3. Simplify graph to `planner → searcher → synthesizer`.
4. Run: `uv run python -m greenflags ask "我想避雷办理日本签证"`.

See the main development roadmap in the project README and architecture doc.

---

## Troubleshooting

### Docker: `Cannot connect to the Docker daemon`

Start Docker Desktop.app and wait until it says "Running".

### `docker compose up` pulls forever

Check network; or run `docker compose pull redis qdrant` once manually.

### Qdrant healthcheck fails in `docker compose ps`

Qdrant may still work. Test with `curl http://localhost:6333/healthz`. Some images lack `curl` inside the container — host curl is enough for Phase 0.

### `uv: command not found`

Re-open terminal after installing uv, or add `~/.local/bin` to `PATH`.

### `pytest` collects 0 tests

Run from repo root with: `uv run pytest backend/tests/unit -v`

### DeepSeek works in browser but not in script

- Key must be in `.env` at repo root (or path passed to `load_dotenv`).
- LiteLLM expects `DEEPSEEK_API_KEY` env var (set automatically from `.env` when using pydantic-settings in app; smoke script needs `load_dotenv` or export in shell).

Export for one-off terminal tests:

```bash
export $(grep -v '^#' .env | xargs)
```

### Port 6379 or 6333 already in use

```bash
lsof -i :6379
lsof -i :6333
```

Stop the conflicting process or change ports in `docker-compose.yml` (and update `REDIS_URL` / `QDRANT_URL` in `.env`).

---

## Quick Reference Commands

```bash
# Repo root
cd ~/Desktop/green-flags   # adjust to your clone path

# Infra
docker compose up -d redis qdrant
docker compose ps
docker compose stop redis qdrant

# Deps
uv sync --all-packages --group dev
uv sync --package greenflags-backend

# Test
uv run pytest backend/tests/unit -v
uv run ruff check backend/src/greenflags

# Later (Phase 1+)
cd backend && uv run python -m greenflags serve
cd frontend && uv run streamlit run app.py
```

---

## How to Use AI in Phase 0


| Good                                        | Avoid                                 |
| ------------------------------------------- | ------------------------------------- |
| "What does `uv sync --package` mean?"       | "Set up my entire environment for me" |
| "Explain this pytest failure"               | Pasting API keys into chat            |
| "Why does LiteLLM need `deepseek/` prefix?" | Skipping the smoke test               |


---

*Last updated: 2026-05-26 — matches Green Flags repo layout (`greenflags` package, `green-flags` project name).*