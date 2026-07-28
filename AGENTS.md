## Learned User Preferences

- Wants to understand technical details firsthand; use AI to explain, review, and unblock—not to implement whole modules blindly.
- Prefers phased, learning-first guides with explicit exit criteria (`docs/phase-0-environment.md`, `docs/phase-1-mvp.md`).
- Chose single monorepo layout, Streamlit for Phase 1 UI, DeepSeek for development LLM, and Anthropic for final demo runs.
- Expects step-by-step walkthroughs when implementing pipeline steps (MediaCrawler, MCP adapter, agent nodes).
- Bottom-up build order: get real crawl data working before polishing agents or UI.

## Learned Workspace Facts

- Project is Green Flags (绿旗助手): multi-agent Chinese UGC pitfall research using LangGraph, MCP, and MediaCrawler.
- Monorepo directory name `green-flags` (no spaces in path); `backend` (`greenflags`), `mcp-server` (`media_crawler_mcp`), and `frontend` (Streamlit).
- Spec in `AvoidPit-Agent-SPEC.md`; original codename was `avoidpit-agent`.
- Python 3.11+ via `uv`; run with `uv run python -m greenflags ask "..."` or `uv run python -m greenflags serve`.
- Phase 1 MVP graph: `planner → searcher → [passthrough filter] → synthesizer → [stub reflector]`.
- MediaCrawler lives at `third_party/MediaCrawler`; XHS `--type search` uses keyword API, not homepage feed scanning.
- MediaCrawler does not keyword-filter comments; relevance comes from XHS search results, not local grep.
- Local infra: Redis (cache) and Qdrant (vectors) via `docker compose up -d redis qdrant`.

## Cursor Cloud specific instructions

Setup (`uv` + Python 3.11) and the dependency-refresh update script (`uv sync --all-packages --group dev`, then `uv pip install -r frontend/requirements.txt`) are already applied on VM startup. Standard commands live in the README and `docs/phase-0-environment.md`; notes below are the non-obvious caveats.

- **Run services** (no Docker in this env): backend API `uv run python -m greenflags serve --reload` (`:8000`, docs at `/docs`, health at `/api/health`); frontend `cd frontend && uv run streamlit run app.py --server.port=8501 --server.address=0.0.0.0 --server.headless=true` (`:8501`); one-shot CLI `uv run python -m greenflags ask "我想避雷办理日本签证"`.
- **Streamlit is NOT a workspace package** — it is installed into the shared `.venv` from `frontend/requirements.txt`. `uv sync` prunes it, so always re-run `uv pip install -r frontend/requirements.txt` after any `uv sync` (the update script already orders these correctly).
- **`.env`**: copy `.env.example` → `.env` (gitignored) once. The full pipeline (query → report) needs `DEEPSEEK_API_KEY`; without it the graph still runs end-to-end to the LLM call and fails with `litellm.AuthenticationError` (frontend shows "No report generated"). Health/UI and unit tests need no keys.
- **Redis/Qdrant are optional** and absent here; the app degrades gracefully (`/api/health` reports them as errored, pipeline/CLI still return reports). Do not treat their absence as a failure.
- **MediaCrawler submodule cannot be checked out**: `.gitmodules` pins commit `ede12ff…` which upstream force-removed, so `git submodule update --init` fails. Real crawls (which also need manual XHS QR-login cookies) are therefore unavailable in cloud. Consequently the MediaCrawler-dependent MCP tests fail to import (`No module named 'config'`): `mcp-server/tests/test_relevance_gate.py` and the 4 `*_wired` cases in `test_adapter.py`.
- **Tests**: `uv run pytest backend/tests/unit -v` passes (18); run MCP tests as `uv run pytest mcp-server/tests --ignore=mcp-server/tests/test_relevance_gate.py` to skip the submodule-only file (19 pass, 4 `*_wired` fail without MediaCrawler).
- **Lint/type-check tooling runs but reports many pre-existing failures** in committed code (`ruff format --check`, `ruff check` one F401, `mypy` strict ~69 errors). These are not caused by environment setup; do not "fix" them as part of setup.
