# Phase 2 — MCP Engineering Guide

> **Goal:** Turn the crawler layer into a reusable, demonstrable MCP server: Claude Desktop/Cursor can call `media-crawler-mcp`, fetch real Chinese UGC data, and the backend can run a multi-platform query without touching MediaCrawler directly.  
> **Duration:** Weeks 3–5  
> **You write:** ~85% of the integration code. AI can explain MediaCrawler internals, review schemas/tests, and help debug platform-specific failures.

---

## What Phase 2 Builds (and What It Skips)


| Included                                                    | Deferred to later                           |
| ----------------------------------------------------------- | ------------------------------------------- |
| Standalone MCP server polish (`stdio` + `sse`)              | Public PulseMCP listing                     |
| Real `search_zhihu` / `search_tieba` wiring where feasible  | Full Bilibili support                       |
| Real `get_post_detail` and `get_comments` for XHS first     | Perfect comment coverage for every platform |
| Backend searcher uses MCP tools for all supported platforms | Full production observability               |
| Redis report cache around graph entrypoints                 | Qdrant semantic dedup                       |
| Claude Desktop / Cursor MCP demo evidence                   | Public hosted service                       |


**The Phase 2 architecture target:**

```text
CLI / API / Claude Desktop / Cursor
        │
        ▼
MCP client
        │ stdio or sse
        ▼
media-crawler-mcp
        │
        ▼
MediaCrawler adapter
        │
        ▼
XHS / Zhihu / Tieba data files and APIs
```

Phase 1 proved that the end-to-end agent can produce a grounded report from real XHS data. Phase 2 makes the data layer a clean product surface: reliable tools, clear schemas, tests, rate limits, and an external demo.

---

## Prerequisites

- Phase 1 complete and committed.
- XHS cookie or saved QR login session still works.
- Docker Redis is running: `docker compose up -d redis`.
- You can run:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
uv run python -m greenflags ask "我想避雷办理日本签证"
```

### Conventions (read once)


| Topic               | Use this                                           | Avoid                                                    |
| ------------------- | -------------------------------------------------- | -------------------------------------------------------- |
| MCP tool boundary   | `mcp-server/src/media_crawler_mcp/tools/*.py`      | Importing MediaCrawler inside backend agents             |
| MediaCrawler access | `mediacrawler_adapter.py` only                     | Direct imports from `third_party/MediaCrawler` elsewhere |
| Platform rollout    | XHS detail/comments first, then Zhihu/Tieba search | Trying to solve every platform at once                   |
| Validation          | Unit tests plus one real manual crawl              | Trusting stubbed `[]` responses                          |
| Demo proof          | Screenshot/tool transcript from Claude or Cursor   | Only CLI evidence                                        |


**Core invariant:** The backend never knows how MediaCrawler works. It only calls MCP tools and receives sanitized dicts.

---

## Step 1 — Audit the Current MCP Surface

Start by listing what exists after Phase 1:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path

uv run python - <<'PY'
import asyncio
from media_crawler_mcp.server import mcp

async def main():
    tools = await mcp.list_tools()
    print([tool.name for tool in tools])

asyncio.run(main())
PY
```

Expected tools (registered across `tools/xhs.py`, `zhihu.py`, `tieba.py`, `bilibili.py`):

```text
health_check
search_xhs
search_xhs_batch
get_xhs_post_detail
search_zhihu
search_tieba
search_bilibili
get_post_detail
get_comments
```

Then inspect the adapter TODOs:

```bash
rg "TODO \\(Phase 2\\)|platform_not_yet_implemented|return \\[\\]" mcp-server/src/media_crawler_mcp
```

> **Reality check — what Phase 1 actually left behind.** Most of these tools are *registered but empty*. As of Phase 1 the adapter only implements XHS:
>
> - `_raw_search_batch()` routes `xhs` to `_configure_xhs → _run_xhs_crawler → _read_xhs_jsonl`; every other platform logs `platform_not_yet_implemented` and returns `[]`.
> - `_raw_post_detail()` and `_raw_get_comments()` are stubs (`return None` / `return []`, both marked `TODO (Phase 2)`).
> - The backend searcher only fans out to XHS: `_MCP_SEARCH_PLATFORMS = frozenset({Platform.XHS})` in `backend/src/greenflags/agents/searcher.py`.
>
> So Phase 2 is not "build new tools" — it is "make the registered-but-empty tools real, one platform at a time."

**Learn:** A tool existing in MCP does not mean it is real. Phase 2 is about replacing "registered but empty" paths with measured, platform-specific behavior.

**Exit check:** You can explain which tools are real today (XHS search only), which are stubs (`get_comments`, `get_post_detail`, all non-XHS search), and which one you will implement first.

---

## Step 2 — Define the Tool Contract Before Coding

Update `docs/mcp-server.md` before changing code. Treat it as the public contract.

For each tool, write:

- Required parameters and valid ranges.
- Return fields.
- Whether it is fully implemented, partial, or stubbed.
- Failure mode: `[]` / `null` plus warning log, not uncaught exception.
- Auth requirement: cookie, QR session, or anonymous.

Use these normalized shapes:

```python
Post = {
    "platform": "xhs|zhihu|tieba|bilibili",
    "post_id": "...",
    "title": "...",
    "content": "...",
    "author_pseudonym": "...",
    "author_id_hash": "...",
    "upvotes": 123,
    "comment_count": 45,
    "created_at": "...",
    "url": "...",
    "images": [],
}

Comment = {
    "platform": "xhs|zhihu|tieba|bilibili",
    "comment_id": "...",
    "parent_post_id": "...",
    "parent_comment_id": None,
    "content": "...",
    "author_pseudonym": "...",
    "upvotes": 12,
    "created_at": "...",
}
```

**Learn:** MCP tools are product APIs. If the schema is vague, the agent layer becomes defensive and messy.

**Exit check:** `docs/mcp-server.md` tells a new user what every tool does without reading source code.

---

## Step 3 — Make XHS Detail and Comments Real

Phase 1 XHS search works by configuring MediaCrawler, running a browser session, then reading jsonl output. Now add the high-value follow-up tools.

**Files:**

```text
mcp-server/src/media_crawler_mcp/adapters/mediacrawler_adapter.py
mcp-server/src/media_crawler_mcp/tools/xhs.py
mcp-server/tests/test_adapter.py
```

### 3a — Read MediaCrawler's XHS methods

Do not guess method names. Inspect the source:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
rg "get_note|comment|batch_get" third_party/MediaCrawler/media_platform/xhs -n
```

Find:

- How a note detail is fetched.
- How comments are fetched.
- Whether the method writes jsonl, returns objects, or both.
- Which config flags enable comment crawling.

### 3b — Implement `_raw_post_detail`

Start with XHS only:

```python
async def _raw_post_detail(self, platform: str, post_id: str) -> dict | None:
    if platform != "xhs":
        return None
    ...
```

Keep the pattern from `_raw_search_batch`:

1. Validate `_MC_PATH`.
2. Configure MediaCrawler globals.
3. Run the minimal crawler action.
4. Read back from jsonl if MediaCrawler writes to disk.
5. Return raw dicts and let `_sanitize_post()` normalize them.

### 3c — Implement `_raw_get_comments`

XHS comments are the highest-value data source for Green Flags. Implement this before adding more platforms.

Rules:

- Return at most `limit`.
- Preserve `parent_post_id`.
- Do not expose raw user IDs.
- If the platform blocks comments or auth expires, return `[]` and log a warning.

**Learn:** "Search result" posts often summarize content. Comment sections contain the real user experiences that make the project valuable.

**Test:**

```bash
uv run pytest mcp-server/tests/test_adapter.py -q
```

**Manual check:**

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
uv run python - <<'PY'
import asyncio
from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

async def main():
    adapter = get_adapter()
    posts = await adapter.search_batch("xhs", ["日本签证避雷"], limit_per_keyword=3)
    print("posts", len(posts))
    if posts:
        comments = await adapter.get_comments("xhs", posts[0]["post_id"], limit=10)
        print("comments", len(comments))
        print(comments[:1])

asyncio.run(main())
PY
```

**Exit check:** `get_comments("xhs", post_id)` returns real comments for at least one post from a real search.

---

## Step 4 — Wire Zhihu Search Conservatively

Zhihu is useful because it contains longer-form explanations, but it may have different auth and anti-crawl behavior. Implement search first; leave comments/detail partial if needed.

**Files:**

```text
mcp-server/src/media_crawler_mcp/tools/zhihu.py
mcp-server/src/media_crawler_mcp/adapters/mediacrawler_adapter.py
backend/src/greenflags/agents/searcher.py
```

### 4a — Learn MediaCrawler's Zhihu path

```bash
rg "class .*Zhihu|zhihu|search" third_party/MediaCrawler/media_platform/zhihu -n
rg "ZHIHU|zhihu" third_party/MediaCrawler/config -n
```

Write down:

1. Does Zhihu support keyword search?
2. Does it require cookie login?
3. Where does it write jsonl?
4. What fields represent answer/article IDs, title, content, votes, and URL?

### 4b — Add platform-specific config

Do not overload `_configure_xhs`. Add a separate helper:

```python
def _configure_zhihu(keyword: str, limit: int, **kwargs: Any) -> None:
    ...
```

Then route inside `_raw_search_batch`:

```python
if platform == "xhs":
    ...
if platform == "zhihu":
    ...
```

### 4c — Normalize fields

Update `_sanitize_post()` only if needed. Prefer platform-specific raw mapping before the shared sanitizer when fields differ too much.

**Learn:** A single "Post" schema is a convenience for the agent layer, not proof that every platform has the same data model.

**Test:**

```bash
uv run pytest mcp-server/tests/test_adapter.py -q
```

**Manual check:**

```bash
uv run python - <<'PY'
import asyncio
from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

async def main():
    posts = await get_adapter().search("zhihu", "日本签证 踩坑", limit=5)
    print(len(posts))
    for post in posts[:2]:
        print(post["post_id"], post["title"][:50], post["url"])

asyncio.run(main())
PY
```

**Exit check:** `search_zhihu` returns real sanitized items or a documented, tested `unavailable` result if MediaCrawler's Zhihu path is not viable locally.

---

## Step 5 — Wire Tieba Search as a Low-Cost Platform

Tieba data is noisier but useful for forum-style pitfalls. Treat it as a secondary platform.

**Files:**

```text
mcp-server/src/media_crawler_mcp/tools/tieba.py
mcp-server/src/media_crawler_mcp/adapters/mediacrawler_adapter.py
backend/src/greenflags/agents/searcher.py
```

Follow the same process:

```bash
rg "tieba|Tieba|search" third_party/MediaCrawler/media_platform/tieba -n
rg "TIEBA|tieba" third_party/MediaCrawler/config -n
```

Implementation order:

1. `_configure_tieba(...)`.
2. `_run_tieba_crawler(...)` or a shared runner if MediaCrawler's entrypoint matches XHS.
3. `_read_tieba_jsonl(...)`.
4. Adapter tests with sample rows.
5. One real manual crawl.

**Scope guard:** If Tieba blocks or returns too much spam, do not spend a week polishing it. A partial implementation plus clear docs is acceptable for Phase 2.

**Exit check:** Backend can include Tieba in `target_platforms` without waiting on a stub delay or crashing the graph.

---

## Step 6 — Re-enable Multi-Platform Backend Search

Phase 1 intentionally limited MCP search to XHS:

```text
backend/src/greenflags/agents/searcher.py
```

After at least one additional platform works, update the active platform set:

```python
_MCP_SEARCH_PLATFORMS = frozenset({Platform.XHS, Platform.ZHIHU, Platform.TIEBA})
```

Keep XHS batched because it launches a browser. For Zhihu/Tieba, choose the simplest safe path:

- If the platform crawler is browser-backed, batch keywords.
- If it is lightweight HTTP/API-backed, per-keyword calls are fine.
- Always dedupe posts before fetching comments.

**Learn:** The searcher should optimize around resource shape. Browser crawlers are session-level resources; lightweight API calls can be request-level resources.

**Manual check:**

```bash
uv run python -m greenflags ask "我想避雷租房中介" --platforms xhs,zhihu,tieba
```

Expected:

- Graph completes.
- No long delay from unimplemented platforms.
- Report citations include only platforms that returned real evidence.
- Empty platforms are logged, not fatal.

---

## Step 7 — Wire the Redis Report Cache

The Redis helpers are **already written** — your job is to *call* them, not build them. Open `backend/src/greenflags/storage/redis_client.py` and confirm:

- `get_cached_report(query, platforms) -> dict | None`
- `set_cached_report(query, platforms, report) -> None`
- `_cache_key()` already hashes `query + sorted(platforms)` and `setex`-es with `settings.cache_ttl_seconds` (24h).

Phase 2 should call these around graph entrypoints, not inside individual agents.

### 7a — Cache the final report

Wrap CLI/API graph execution:

1. Before graph invoke, check cache by query + platforms.
2. If hit, return cached report.
3. If miss, run graph and cache final report.
4. Never cache errors or empty "no report generated" responses.

**Files:**

```text
backend/src/greenflags/__main__.py
backend/src/greenflags/api/chat.py
backend/src/greenflags/storage/redis_client.py
```

### 7b — Add trace metadata

Add a cache hit/miss trace event so the user can see why a second run is faster.

Do not overcomplicate this with partial corpus caching yet. Full report caching is enough.

**Manual check:**

```bash
docker compose up -d redis

time uv run python -m greenflags ask "我想避雷日本签证材料"
time uv run python -m greenflags ask "我想避雷日本签证材料"
```

Expected: the second run should avoid browser crawling and finish much faster.

**Learn:** Cache at the most stable boundary first. In Green Flags, the stable boundary is "same user query + same platform set → same report for 24h."

---

## Step 8 — Harden Health Checks

`health_check` should tell the truth without doing a costly crawl.

Current target:

```json
{
  "status": "ok",
  "platforms": {
    "xhs": "ok",
    "zhihu": "unavailable",
    "tieba": "ok",
    "bilibili": "stub"
  }
}
```

Recommended rules:

- `ok`: code path exists and required local auth/session/config exists.
- `unavailable`: code path exists but local auth/session/config is missing.
- `stub`: tool is registered but intentionally not implemented.
- `error: ...`: unexpected exception.

**Test:**

```bash
uv run python - <<'PY'
import asyncio
from media_crawler_mcp.server import health_check

async def main():
    print(await health_check())

asyncio.run(main())
PY
```

**Exit check:** Health check output matches real platform readiness. It should not claim `ok` just because `third_party/MediaCrawler` exists.

---

## Step 9 — Validate MCP Outside the Backend

Phase 2 exit requires proving this is a reusable MCP server, not just an internal adapter.

### 9a — Stdio smoke test

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
MCP_TRANSPORT=stdio uv run media-crawler-mcp
```

This starts a JSON-RPC stdio server, so the terminal may look quiet. Stop it with Ctrl-C after confirming no startup crash.

### 9b — SSE smoke test

```bash
MCP_TRANSPORT=sse MCP_SSE_PORT=8001 uv run media-crawler-mcp
```

In another terminal:

```bash
curl -i http://localhost:8001/sse
```

Expected: HTTP SSE response headers or a connected event stream.

### 9c — Cursor or Claude Desktop demo

Configure the MCP server as a local command:

```json
{
  "mcpServers": {
    "media-crawler-mcp": {
      "command": "uv",
      "args": ["run", "media-crawler-mcp"],
      "cwd": "${workspaceFolder}",
      "env": {
        "MCP_TRANSPORT": "stdio",
        "MEDIACRAWLER_HEADLESS": "false",
        "MEDIACRAWLER_MAX_KEYWORDS_PER_RUN": "1"
      }
    }
  }
}
```

Ask the client:

```text
Use media-crawler-mcp to search Xiaohongshu for "日本签证避雷" and show 3 post titles with URLs.
```

Save one screenshot or transcript snippet for the README later.

**Learn:** MCP is the portfolio story. The crawler layer should be useful even when the LangGraph backend is not running.

---

## Step 10 — Tests and Quality Gates

Run fast tests after every platform increment:

```bash
uv run pytest mcp-server/tests -q
uv run pytest backend/tests -q
uv run ruff check .
```

Before closing Phase 2, run:

```bash
uv run pytest -q
uv run python -m greenflags ask "我想避雷办理日本签证"
uv run python -m greenflags ask "我想避雷租房中介" --platforms xhs,zhihu,tieba
```

If a real platform test depends on login state, mark it as manual in docs instead of making CI flaky.

**Unit test targets:**

- Keyword normalization and capping.
- Jsonl readback per platform.
- Sanitization hashes author IDs.
- MCP tools clamp limits.
- Adapter returns `[]`/`None` on crawler errors.
- Searcher skips unavailable platforms without delaying the graph.
- Cache hit returns the cached report.

---

## Debugging Playbook

### Tool exists but returns `[]`

Check in order:

1. Does `health_check` mark the platform `ok`?
2. Did MediaCrawler write a jsonl file under `third_party/MediaCrawler/data/<platform>/jsonl/`?
3. Does the jsonl row contain `source_keyword`?
4. Is your reader filtering by the same keyword string MediaCrawler wrote?
5. Did the platform require a cookie or QR session?

### MCP stdio hangs or prints junk

Stdio transport must write only JSON-RPC to stdout. Logs must go to stderr.

Check:

```text
mcp-server/src/media_crawler_mcp/server.py
```

Keep `structlog.PrintLoggerFactory(file=sys.stderr)` for stdio.

### Browser opens too many windows

Re-check batching:

```bash
MEDIACRAWLER_MAX_KEYWORDS_PER_RUN=1 uv run python -m greenflags ask "我想避雷租房中介"
```

If one keyword works but all keywords explode, the problem is batching/session lifecycle, not the agent graph.

### Reports cite irrelevant posts

Do not fix this in the MCP server. The MCP layer fetches data; relevance belongs in:

```text
backend/src/greenflags/agents/filter.py
backend/src/greenflags/tools/relevance.py
backend/src/greenflags/agents/synthesizer.py
```

---

## Phase 2 Exit Criteria

You are done when all are true:

- `media-crawler-mcp` starts in `stdio` mode without corrupting stdout.
- `health_check` reports truthful platform readiness.
- `search_xhs_batch` still works and does not open one browser per keyword.
- `get_comments` returns real XHS comments for at least one searched post.
- At least one additional platform (`zhihu` or `tieba`) is either working end-to-end or explicitly documented as unavailable with a clear reason.
- Backend can run `--platforms xhs,zhihu,tieba` without crashing or waiting on stubs.
- Redis report cache makes a repeated identical query faster.
- Tests pass: `uv run pytest -q`.
- You have one screenshot/transcript of Claude Desktop or Cursor calling the MCP server directly.

---

## Portfolio Deliverables

At the end of Phase 2, create:

- `docs/mcp-server.md` updated as a public reference.
- A short README section: "Use Green Flags as an MCP server."
- One screenshot or terminal capture of an external MCP client calling `search_xhs_batch`.
- A short engineering note:

```text
用 MCP 协议封装中文 UGC 数据采集层：为什么我把爬虫从 Agent 后端拆出来
```

Suggested outline:

1. Why Chinese UGC data is hard for general LLMs.
2. Why MCP is a good boundary for crawler tools.
3. How rate limits, PII hashing, and error isolation live in the MCP layer.
4. What went wrong with browser-per-keyword crawling.
5. What Phase 3 will improve: filtering, reflection, evals, and dedup.

---

## What Comes Next

Phase 3 is quality work:

- Replace the Phase 1 filter passthrough with the real LLM batch classifier.
- Enable the reflector loop.
- Add Qdrant semantic dedup for near-duplicate comments.
- Build an eval set and measure whether reflection improves report coverage.

Do not start Phase 3 until Phase 2's MCP boundary is stable. A flaky crawler layer makes every agent-quality experiment noisy.