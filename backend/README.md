# greenflags-backend

FastAPI backend and LangGraph multi-agent orchestrator for [Green Flags](../README.md).

```bash
uv sync --package greenflags-backend
uv run python -m greenflags ask "我想避雷办理日本签证"
uv run python -m greenflags ask "我想避雷办理日本签证" --output-md ../reports/jp-visa.md
uv run python -m greenflags serve
```

Final reports are audit-stored automatically in `REPORT_AUDIT_DIR`
(`./data/reports` by default) as `.md` plus `.json` files.
