# Manual End-to-End Test

Use this checklist when you want to verify the pipeline from a clean terminal.

## 1. Start Local Services

```bash
docker compose up -d redis qdrant
```

Exit criteria:

- Redis and Qdrant containers are running.
- `docker compose ps` shows both as healthy/running.

## 2. Check Code Health

```bash
uv run ruff check backend/src/greenflags backend/tests/unit frontend/app.py
uv run pytest backend/tests/unit
```

Exit criteria:

- Ruff reports `All checks passed!`.
- Unit tests pass.

## 3. Verify the Generic Web Search Lane

```bash
uv run python -m greenflags web-search "日本旅游签证 材料 官方" --limit 2 --json-output
```

What to inspect:

- The JSON has a non-empty `documents` array.
- At least one result has `source_type: "official"` for official/process-heavy
  queries.
- `trust_score` is higher for official sources than agency/blog/forum sources.

This command runs only the `web_searcher` node. It is the fastest way to verify
WebRAG without needing MediaCrawler login state.

## 4. Run Full CLI Pipeline

First actively validate the requested platform sessions:

```bash
uv run python -m greenflags auth status \
  --platforms xhs,zhihu,tieba,weibo
```

Possible statuses are `authenticated`, `expired`, `missing`, `stub`, and
`probe_failed`. Refresh one platform explicitly with:

```bash
uv run python -m greenflags auth login weibo
```

The login command opens a visible browser/QR image and re-probes the platform
after the scan. It does not crawl content.

Interactive clarifier path:

```bash
uv run python -m greenflags ask \
  "我想避雷日本签证办理中常见踩坑点" \
  --platforms xhs \
  --clarify \
  --output-md data/reports/jp-visa-e2e.md
```

Non-interactive path:

```bash
uv run python -m greenflags ask \
  "我35岁，在上海工作，准备申请日本旅游签证；有稳定工资流水、在职证明、过去有美国签证，想避雷材料、领区、代办和出签时间常见坑点" \
  --platforms xhs \
  --output-md data/reports/jp-visa-e2e.md
```

Exit criteria:

- A Markdown report is written to `data/reports/jp-visa-e2e.md`.
- With `--clarify`, the CLI runs `clarifier_node` as a pre-graph pass; the
  research graph itself still starts at `planner` (no in-graph `clarifier` node).
- The search trace reports non-zero `comments` when XHS auth/session is valid
  and searched posts have accessible comments.
- The trace includes `web_searcher` when the planner decides web evidence is
  useful.
- The final report separates UGC citations from web citations.
- Before a fresh crawl, every wired requested platform is actively probed.
- An expired/missing CLI session prompts for QR login, validates the new
  session, and resumes the pending crawl once.
- The API emits `auth_required` and stops instead of returning an empty corpus;
  Streamlit presents one login action at a time and retries after all required
  sessions validate.

## 5. Run Frontend Stream

Terminal A:

```bash
uv run python -m greenflags serve
```

Terminal B:

```bash
cd frontend
uv run streamlit run app.py
```

Then open the Streamlit URL and ask the same Japan visa question.

Exit criteria:

- The trace panel shows the agent sequence.
- Web search results appear as `Web: ... results, ... documents` when WebRAG is
  used.
- The final report renders in the UI.

### Routing SSE matrix (no crawl side effects)

Also exercise these chat turns before a full research run:

| Prompt | Expect |
|---|---|
| `请告诉我怎么使用green flag` | `turn_ack` → `turn_classified(product_help)` → `route_decision(introduce_product)` → `chat_reply` → `[DONE]`; no planner/searcher |
| `帮我避雷一下` (underspecified) | clarification / correlation; no planner/searcher |
| Follow-up inside an existing topic with enough memory (e.g. `那押金呢？`) | answer-from-memory or offer; no crawler/auth when memory is sufficient |
| Bare `继续` without a matching research-offer correlation | clarify/offer again; never crawl |
| Explicit new subject while a topic is active | `start_new_session` / scope transition; research only after the post-scope decision |

## Notes

- Full CLI/frontend E2E depends on valid LLM keys and MediaCrawler login/session
  state.
- Use `--skip-auth-check` only for offline/debug runs. It restores the old
  behavior where crawler auth failures may appear as empty results.
- Comment bodies are fetched for the top XHS posts after search. The local
  control is `MEDIACRAWLER_FETCH_COMMENTS_TOP_N`; set it to `0` only when you
  intentionally want a faster post-only crawl.
- If MediaCrawler is not logged in, verify WebRAG separately with the
  `web-search` command first.
- Public web search can be rate-limited or blocked by individual pages. The
  node keeps useful search snippets as fallback evidence when page extraction
  fails.
