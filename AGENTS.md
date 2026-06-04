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
