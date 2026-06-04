# Phase 1 — MVP Guide

> **Goal:** `uv run python -m greenflags ask "我想避雷办理日本签证"` prints a structured report with ≥ 3 citations sourced from real Xiaohongshu data.  
> **Duration:** Weeks 1–2  
> **You write:** ~80% of the critical code. AI explains, reviews, and unblocks.

---

## What Phase 1 Builds (and What It Skips)


| Included                                  | Deferred to later              |
| ----------------------------------------- | ------------------------------ |
| MediaCrawler submodule + XHS login        | Zhihu / Tieba (Phase 2)        |
| MCP server: `search_xhs`, `get_comments`  | `search_zhihu`, `search_tieba` |
| Planner → Searcher → Synthesizer pipeline | Filter agent (Phase 3)         |
| CLI end-to-end                            | Reflector loop (Phase 3)       |
| Unit tests for each layer                 | Qdrant dedup (Phase 3)         |


**The graph runs as:** `planner → searcher → [passthrough filter] → synthesizer → [stub reflector] → END`

You will make two small code changes to enable this simplified path before wiring everything up.

---

## Prerequisites

- Phase 0 complete (uv sync, tests pass, DeepSeek smoke test OK)
- Xiaohongshu account on your phone (QR code login)
- Docker running (Redis + Qdrant containers from Phase 0)

### Conventions (read once)


| Topic                 | Use this                                                           | Avoid                                                                                                     |
| --------------------- | ------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------- |
| Python / deps         | `uv run …` from repo root (or `cd backend` for `greenflags`)       | Bare `python` / `pip install` unless noted                                                                |
| MediaCrawler deps     | `./scripts/install_mediacrawler_deps.sh` (full `requirements.txt`) | Partial installs (`uv sync --extra mediacrawler` only) — causes `No module named 'cv2'`, `aiomysql`, etc. |
| FastMCP 3.x           | `await mcp.list_tools()`                                           | `mcp._tool_manager` (removed in FastMCP 3)                                                                |
| Adapter path          | `_MC_PATH` = `parents[4]` → `third_party/MediaCrawler`             | `parents[6]` (wrong — points outside the repo)                                                            |
| Empty adapter results | Read logs for `mediacrawler_search_failed`                         | Assuming crawl worked when `Got 0 posts`                                                                  |


---

## Step 1 — Add MediaCrawler as a Submodule

From the repo root:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
git submodule add https://github.com/NanmiCoder/MediaCrawler third_party/MediaCrawler
git submodule update --init --recursive
```

Verify:

```bash
ls third_party/MediaCrawler
# Should show: main.py, requirements.txt, media_platform/, config/, ...
```

**Learn:** A git submodule pins an exact commit of an external repo inside yours without copying its code. `third_party/MediaCrawler` becomes a pointer to a specific MediaCrawler commit.

---

## Step 2 — Install MediaCrawler Dependencies

MediaCrawler has its own `requirements.txt` separate from the uv workspace. Install into the **same venv** the workspace uses:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
# Install the full MediaCrawler stack into the uv workspace venv (same Python as `uv run`)
./scripts/install_mediacrawler_deps.sh

cd third_party/MediaCrawler

# Install Playwright Chromium for the same venv as `uv run`
cd ~/Desktop/green-flags   # adjust to your clone path
uv run playwright install chromium
```

Verify Playwright:

```bash
uv run python -c "from playwright.sync_api import sync_playwright; print('playwright ok')"
```

**Learn:** MediaCrawler drives a real headless Chrome browser via Playwright. It logs in as a real user — without a valid session, platforms return empty results or 403s.

---

## Step 3 — Get XHS Login Working (You Do This Manually)

This is the most important step in Phase 1. No code to write — only browser interaction.

### 3a — QR Code Login

```bash
cd ~/Desktop/green-flags/third_party/MediaCrawler

uv run python main.py --platform xhs --lt qrcode --type search --keywords "test"
```

A browser window will open and show a QR code. Open the **Xiaohongshu app** on your phone → Profile → top-right scan icon → scan. You have ~20 seconds.

After scanning: the terminal will start fetching posts. Ctrl-C once you see it working.

### 3b — Verify it fetches real data

```bash
uv run python main.py --platform xhs --lt cookie --type search --keywords "日本签证避雷" --start 1
```

Expected: posts saved under **MediaCrawler’s repo** (paths are relative to where you run `main.py`):

```
third_party/MediaCrawler/data/xhs/jsonl/search_contents_YYYY-MM-DD.jsonl
third_party/MediaCrawler/data/xhs/jsonl/search_comments_YYYY-MM-DD.jsonl
```

Default format is **jsonl** (`SAVE_DATA_OPTION = "jsonl"` in `config/base_config.py`), not CSV.

```bash
cd third_party/MediaCrawler
ls -la data/xhs/jsonl/
head -1 data/xhs/jsonl/search_contents_*.jsonl
```

You should see real post JSON (`note_id`, `title`, `desc`, `liked_count`, etc.).  
**Not** `green-flags/data/` at the project root — that folder is for Green Flags app SQLite/cache later.

**If QR login fails:** see `docs/mediacrawler-setup.md` for cookie-based login as fallback.

### Step 3 troubleshooting (CDP port 9222 / Playwright Chromium)

**Symptom A — logs spam `CDP port 9222 is not accessible` for ~60s**

MediaCrawler defaults to `CDP_CONNECT_EXISTING = True`, which expects *you* to start Chrome with remote debugging on port 9222. For first-time login, change in `third_party/MediaCrawler/config/base_config.py`:

```python
CDP_CONNECT_EXISTING = False  # MediaCrawler launches Chrome for you
```

**Symptom B — crash ends with `Executable doesn't exist at .../ms-playwright/chromium-1124`**

Playwright’s bundled Chromium is not installed for the Python you use to run MediaCrawler. Install with the **same** interpreter as `main.py`:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
uv run playwright install chromium
```

(Using a system `playwright install` can target a different Python than `uv run`.)

**Retry after both fixes:**

```bash
cd ~/Desktop/green-flags/third_party/MediaCrawler
uv run python main.py --platform xhs --lt qrcode --type search --keywords "test"
```

You should see Chrome open (not 60s of port-9222 warnings), then a QR code. Have the Xiaohongshu app ready before running.

**Learn:** Look at the CSV columns — `note_id`, `desc`, `nickname`, `liked_count`, `comment_count`. These are exactly the fields `_sanitize_post()` maps in the adapter. Cross-reference:

```
backend/src/greenflags/agents/  ← only sees sanitized dicts
mcp-server/src/media_crawler_mcp/adapters/mediacrawler_adapter.py  ← translates raw → sanitized
third_party/MediaCrawler/  ← raw data
```

---

## Step 4 — Understand MediaCrawler's Python API

Before you write the adapter, **read the source**. This is mandatory — you need to know what you're calling.

```bash
# Core XHS crawler
cat third_party/MediaCrawler/media_platform/xhs/core.py | head -100

# Config object (how login/cookies are passed)
cat third_party/MediaCrawler/config/base_config.py | head -60
```

Key things to find and note down:

1. What class handles XHS search? (likely `XiaoHongShuCrawler` or similar in `media_platform/xhs/`)
2. What method runs a keyword search?
3. What does each method return, and what format is the data in?
4. How does it accept cookies? (config object, env var, or file?)

**Exercise:** Write a short script that runs one XHS search via `CrawlerFactory` (see `third_party/MediaCrawler/tmp/mc_test.py` for a template). Results land in `data/xhs/jsonl/` — MediaCrawler does not return posts in memory.

```bash
cd ~/Desktop/green-flags/third_party/MediaCrawler
uv run python tmp/mc_test.py
# Then: head -1 data/xhs/jsonl/search_contents_*.jsonl
```

When jsonl has real `note_id` / `desc` lines, you're ready to wire the adapter.

---

## Step 5 — Wire the MCP Adapter

**File:** `mcp-server/src/media_crawler_mcp/adapters/mediacrawler_adapter.py`

Phase 1 implements `**_raw_search` for XHS only**. `_raw_post_detail` and `_raw_get_comments` stay stubbed until later.

### How it works (jsonl readback)

MediaCrawler’s `XiaoHongShuCrawler.search()` **writes** posts via `xhs_store` to jsonl — it does not return a list. The adapter therefore:

1. Sets `config.`* for the keyword (`_configure_xhs`)
2. Runs `CrawlerFactory.create_crawler("xhs").start()` inside `third_party/MediaCrawler` (`_run_xhs_crawler`)
3. Reads matching lines from `data/xhs/jsonl/search_contents_YYYY-MM-DD.jsonl` (`_read_xhs_jsonl`)
4. Returns raw dicts; `search()` sanitizes them via `_sanitize_post`

`_MC_PATH` must resolve to the repo’s submodule (`Path(__file__).resolve().parents[4] / "third_party" / "MediaCrawler"`).

The adapter already handles:

- Rate limiting (`asyncio.Lock` per platform, `_RATE_LIMIT_DELAY` sleep) — **don't skip this**
- PII hashing (`_sanitize_post` calls `_hash_user_id`) — already wired for your return values
- Error isolation (your `_raw_`* throwing an exception → adapter catches it, returns `[]`)

So you only need to return a `list[dict]` of raw post dicts. `_sanitize_post` normalises them.

### Test the adapter directly

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
uv run python -c "
import asyncio
from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter

async def main():
    adapter = get_adapter()
    posts = await adapter.search('xhs', '日本签证避雷', limit=5)
    print(f'Got {len(posts)} posts')
    if posts:
        print('Keys:', list(posts[0].keys()))
        print('Content preview:', posts[0]['content'][:100])
        print('URL:', posts[0]['url'])

asyncio.run(main())
"
```

**Exit criterion for this step:** `len(posts) > 0` and `posts[0]['content']` has real Chinese text.

If you get `Got 0 posts`, check logs (do not trust the count alone):

- `mediacrawler_search_failed` + `No module named '…'` → run **Step 2** (`./scripts/install_mediacrawler_deps.sh`)
- `mediacrawler_path_missing` → submodule/path issue; verify `_MC_PATH.exists()` (see Common Blockers)
- Crawl ran but `count=0` → jsonl has no rows for that `source_keyword`; re-run Step 3 or check keyword spelling

---

## Step 6 — Test the MCP Server Standalone

Before the agent uses it, verify the MCP server can be started and responds to tool calls.

```bash
cd ~/Desktop/green-flags/mcp-server
uv run python -c "
import asyncio
from media_crawler_mcp.server import mcp

async def main():
    tools = await mcp.list_tools()
    print('MCP server tools:', [t.name for t in tools])

asyncio.run(main())
"
```

You should see: `search_xhs`, `get_xhs_post_detail`, `search_zhihu`, `search_tieba`, `search_bilibili`, `get_post_detail`, `get_comments`, `health_check`

Then test a real tool call via the MCP client (uses `.env` at repo root — `MCP_SERVER_PATH=./mcp-server`):

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
uv run python -c "
import asyncio
from greenflags.tools.mcp_client import get_mcp_client

async def main():
    client = get_mcp_client()
    tools = await client.list_tools()
    print('Available tools:', tools)
    posts = await client.call_tool('search_xhs', {'keyword': '香港海洋公园避雷·', 'limit': 3})
    print(f'Got {len(posts)} posts via MCP')
    if posts:
        print('Preview:', posts[0].get('content', '')[:80])
    await client.disconnect()

asyncio.run(main())
"
```

Run from **repo root** so `.env` loads (`MCP_SERVER_PATH=./mcp-server`). The client resolves that path against the repo root automatically; legacy `../mcp-server` in `.env` still works via fallback.

**Note:** `search_xhs` via MCP runs a full MediaCrawler crawl (Chrome, 1–3 min). For a quick wiring check, use `list_tools` only first.

**Learn:** This is the exact code path the Searcher agent uses (`tools/mcp_client.py → call_tool`). You're testing the full chain: MCP client → stdio transport → MCP server subprocess → adapter → MediaCrawler.

---

## Step 6.5 — Fix the Searcher: Raw Dicts → Pydantic Models

There is a known gap (marked `# TODO` in `searcher.py`) that you must fix before the graph can run.

`RawCorpus.posts` expects `list[Post]` (Pydantic models), but the Searcher currently collects plain dicts from MCP tool calls. Pydantic will raise a `ValidationError` when you try to build the `RawCorpus`.

**Open** `backend/src/greenflags/agents/searcher.py` and find the section after `results = await asyncio.gather(...)`:

```python
    all_posts: list = []
    all_comments: list = []
    for result in results:
        ...
        posts, comments = result
        all_posts.extend(posts)
        all_comments.extend(comments)

    # TODO: convert raw dicts to Post/Comment models via adapter
    corpus = RawCorpus(
        posts=all_posts,
        ...
    )
```

**Replace** the two lists and the `# TODO` comment with proper model construction. Add the imports at the top of the file:

```python
from greenflags.schemas import Comment, Post
```

Then replace the conversion block:

```python
    typed_posts: list[Post] = []
    typed_comments: list[Comment] = []
    for result in results:
        if isinstance(result, Exception):
            logger.error("searcher_task_failed", error=str(result))
            continue
        posts, comments = result
        for p in posts:
            try:
                typed_posts.append(Post(**p) if isinstance(p, dict) else p)
            except Exception as exc:
                logger.warning("searcher_post_parse_failed", error=str(exc))
        for c in comments:
            try:
                typed_comments.append(Comment(**c) if isinstance(c, dict) else c)
            except Exception as exc:
                logger.warning("searcher_comment_parse_failed", error=str(exc))
```

Then update the `RawCorpus` constructor:

```python
    corpus = RawCorpus(
        posts=typed_posts,
        comments=typed_comments,
        fetch_metadata=FetchMetadata(
            total_posts=len(typed_posts),
            total_comments=len(typed_comments),
            platforms_queried=plan.target_platforms,
            fetch_duration_ms=elapsed_ms,
        ),
    )
```

**Why this matters:** Pydantic's strict validation is one of the system's strengths — it catches schema mismatches at the boundary rather than letting bad data propagate silently. This fix makes that guarantee real.

After this fix, re-run the unit tests:

```bash
cd ~/Desktop/green-flags/backend
uv run pytest tests/unit -v
```

---

## Step 7 — Simplify the Graph for Phase 1

The full graph is `planner → searcher → filter → synthesizer → reflector`.

Two problems if you run it now:

1. `synthesizer_node` reads from `state["filtered_corpus"]` — but without Filter running, this is `None`
2. Reflector will try to evaluate a report quality — fine to let it run, but it adds cost

**Fix 1:** Make the graph bypass Filter — change filter to a passthrough.

Open `backend/src/greenflags/agents/filter.py` and add a short-circuit at the top of `filter_node`:

```python
async def filter_node(state: GraphState) -> GraphState:
    # ── Phase 1: passthrough — copy raw_corpus directly to filtered_corpus ──
    corpus = state["raw_corpus"]
    if corpus is None:
        raise ValueError("filter_node called without raw_corpus")

    from greenflags.schemas import FilteredCorpus
    passthrough = FilteredCorpus(
        posts=corpus.posts,
        comments=corpus.comments,
        decisions=[],
        retained_ratio=1.0,
    )
    return {**state, "filtered_corpus": passthrough}
    # ── Remove the above block and restore original logic in Phase 3 ──
```

**Fix 2:** Make reflector always end (no loop) for Phase 1.

Open `backend/src/greenflags/agents/reflector.py` and add a short-circuit at the top of `reflector_node`:

```python
async def reflector_node(state: GraphState) -> GraphState:
    # ── Phase 1: always end, no loop ──
    from greenflags.schemas import ReflectionDecision
    reflection = ReflectionDecision(
        is_sufficient=True, score=1.0, gaps=[], suggested_new_keywords=[], max_iterations_reached=False
    )
    return {**state, "reflection": reflection, "should_loop": False, "iteration": state["iteration"] + 1}
    # ── Remove and restore original logic in Phase 3 ──
```

Leave a `# Phase 1 stub` comment so you remember to restore them in Phase 3.

---

## Step 8 — Test Each Agent Node in Isolation

Do this **before** running the full graph. Each test is a script you write and run yourself.

### 8a — Planner alone

```bash
cd ~/Desktop/green-flags/backend
uv run python -c "
import asyncio
from greenflags.agents.planner import planner_node

initial_state = {
    'user_query': '我想避雷办理日本签证',
    'session_id': 'test', 'iteration': 0,
    'current_plan': None, 'plan_history': [],
    'raw_corpus': None, 'filtered_corpus': None,
    'report': None, 'reflection': None,
    'should_loop': False, 'trace_events': [],
}

result = asyncio.run(planner_node(initial_state))
plan = result['current_plan']
print('Intent:', plan.refined_intent)
print('Platforms:', plan.target_platforms)
for kg in plan.keyword_groups:
    print(f'  [{kg.angle}]', kg.keywords)
"
```

Expected: 3–5 keyword groups with colloquial Chinese terms (避雷, 踩坑, etc.).

**Troubleshoot prompt issues here.** If keywords look too formal, edit `PLANNER_SYSTEM_PROMPT` in `planner.py` or its template in `llm/prompts/planner.md`.

### 8b — Searcher alone (needs adapter wired from Step 5 + Step 6.5 for typed `Post` models)

```bash
cd ~/Desktop/green-flags/backend
uv run python -c "
import asyncio
from greenflags.agents.planner import planner_node
from greenflags.agents.searcher import searcher_node
from greenflags.schemas import Platform, SearchPlan, KeywordGroup

# Build a minimal plan manually (skip Planner cost)
from greenflags.agents.state import GraphState

async def main():
    state = {
        'user_query': '我想避雷办理日本签证',
        'session_id': 'test', 'iteration': 0,
        'current_plan': SearchPlan(
            refined_intent='日本签证踩坑',
            target_platforms=[Platform.XHS],
            keyword_groups=[KeywordGroup(angle='拒签', keywords=['日本签证避雷', '日签被拒'])],
            expected_post_count_per_platform=5,
        ),
        'plan_history': [], 'raw_corpus': None, 'filtered_corpus': None,
        'report': None, 'reflection': None, 'should_loop': False, 'trace_events': [],
    }
    result = await searcher_node(state)
    corpus = result['raw_corpus']
    print(f'Posts: {len(corpus.posts)}, Comments: {len(corpus.comments)}')
    if corpus.posts:
        print('Sample post:', corpus.posts[0].content[:100])

asyncio.run(main())
"
```

**Exit criterion:** `Posts: N` where N > 0.

### 8c — Synthesizer alone (needs corpus from Step 8b)

Once you have posts, feed them to the Synthesizer directly in a test script. Confirm the JSON output has `sections` and `citations`.

---

## Step 9 — Run the Full CLI

```bash
cd ~/Desktop/green-flags/backend
uv run python -m greenflags ask "我想避雷办理日本签证"
```

Expected output:

```
Query: 我想避雷办理日本签证
Platforms: xhs,zhihu | Deep: False

# 日本签证避雷完全指南

签证申请有几个主要踩坑点...

## 拒签红线 [HIGH]
...
```

With `--json-output`:

```bash
uv run python -m greenflags ask "我想避雷办理日本签证" --json-output | head -50
```

**Phase 1 exit criterion:** The report has ≥ 3 `citations` with real `excerpt` fields (not empty strings) and real `url` values from XHS.

---

## Step 10 — Write Tests for What You Built

Add at least one test covering the adapter integration (with a mock for MediaCrawler so tests don't need live credentials):

```bash
# mcp-server/tests/test_adapter_xhs.py
```

Things worth testing:

- `_sanitize_post` maps all expected keys correctly (edge cases: missing `desc`, missing `user_id`)
- `_sanitize_comment` nests `parent_post_id` correctly
- Rate limit lock is acquired (mock asyncio.sleep to verify it's called)
- Adapter returns `[]` when `_raw_search` raises an exception (resilience)

---

## Phase 1 Exit Criteria

- `third_party/MediaCrawler` submodule added and XHS search returns real posts via `main.py`
- `_raw_search` implemented for XHS; `mcp-server/tests/test_adapter.py` includes wired + sanitize tests
- MCP server `await mcp.list_tools()` works; stdio client `list_tools()` / `search_xhs` work
- `uv run pytest backend/tests mcp-server/tests -v` all pass
- `uv run python -m greenflags ask "我想避雷办理日本签证"` produces a report with ≥ 3 real citations from XHS
- Dev journal updated: what you learned about MediaCrawler's API, any surprises

---

## Common Blockers and How to Handle Them

### MediaCrawler: `ModuleNotFoundError` (e.g. `No module named 'cv2'` or `pandas`)

The adapter imports MediaCrawler, which pulls in `tools/slider_util` → **opencv** (`cv2`) and platform crawlers → **pandas**, etc. Those live in MediaCrawler’s `requirements.txt`, not in the default `uv sync` set.

Fix from repo root (installs **all** of MediaCrawler’s requirements, not a subset):

```bash
./scripts/install_mediacrawler_deps.sh
```

Then re-run the adapter test. If you only see `mediacrawler_search_failed` with a missing-module error (`cv2`, `aiomysql`, `pandas`, …) and `Got 0 posts`, this is almost always the cause.

### MediaCrawler: wrong path / `_MC_PATH.exists()` is False

The adapter resolves `third_party/MediaCrawler` from the repo root (`parents[4]` from `mediacrawler_adapter.py`). Verify:

```bash
uv run python -c "from media_crawler_mcp.adapters.mediacrawler_adapter import _MC_PATH; print(_MC_PATH, _MC_PATH.exists())"
```

### XHS: `NeedVerifyCodeException` / anti-bot challenge

The platform detected automation. Solutions:

1. Re-login via QR code to refresh the session
2. Add more delay: `PER_PLATFORM_DELAY_SECONDS=5` in `.env`
3. Reduce limit: start with `limit=3` instead of 20

### Synthesizer: `json.JSONDecodeError`

DeepSeek occasionally wraps JSON in markdown fences (`json ...` ) despite instructions. Add a strip in `synthesizer.py`:

```python
raw = response.content if hasattr(response, "content") else str(response)
# Strip markdown fences if model adds them despite instructions
raw = raw.strip()
if raw.startswith("```"):
    raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
report_dict = json.loads(raw)
```

Apply the same fix in `planner.py` since it also parses JSON.

### Synthesizer: citations are empty or hallucinated

The model may fabricate citations if the corpus context is too sparse or confusing. Debug by printing `corpus_context` in `_build_corpus_context`:

```python
print("=== CORPUS CONTEXT ===")
print(corpus_context[:2000])
```

If posts have no content (`desc` is empty), your XHS login session may have expired — re-authenticate.

### MCP stdio: `FileNotFoundError: '../mcp-server'`

`MCP_SERVER_PATH` was relative to your shell cwd, not the repo. Use `./mcp-server` in root `.env`, or rely on config auto-resolution (falls back to `repo/mcp-server`).

### MCP stdio: `Failed to parse JSONRPC` / FastMCP banner on stdout

MCP stdio requires **only JSON-RPC on stdout**. FastMCP’s banner and `logger.info` on the server break the client. The repo sets `FASTMCP_LOG_ENABLED=false`, `FASTMCP_SHOW_SERVER_BANNER=false`, and `show_banner=False` in `server.py`. If you still see parse errors, ensure you are on the latest `mcp_client.py` / `server.py`.

### MCP stdio: `RuntimeError: cancel scope` on exit

Harmless-looking traceback when tearing down the subprocess (`AsyncExitStack` + anyio `stdio_client` bug). Fixed in `mcp_client.py` by closing `ClientSession` then `stdio_client` explicitly. After updating, `await client.disconnect()` should exit cleanly with no error.

### FastMCP 3.x: `AttributeError: '_tool_manager'`

Older snippets used `mcp._tool_manager.list_tools()`. In FastMCP 3+, use:

```python
tools = await mcp.list_tools()
names = [t.name for t in tools]
```

### Adapter / MCP: `Got 0 posts` but no obvious error

`adapter.search()` catches exceptions and returns `[]`. Always read structlog lines:

- `mediacrawler_search_failed` — import or crawl failure (fix deps or login)
- `mediacrawler_xhs_search_done count=0` — crawl finished but jsonl had no rows for that keyword

---

## What You'll Have Learned by End of Phase 1

- How MediaCrawler works internally (Playwright, login sessions, data schemas)
- How MCP protocol connects a tool server to a client over stdio
- How LangGraph state flows between nodes
- How LiteLLM routes a call to DeepSeek
- Why fetching **comments** not just posts matters (you'll see the data quality difference)
- How to debug a broken JSON parse from an LLM

These are exactly the talking points for interviews — you should be able to explain each without looking at notes.

---

## What Phase 2 Adds (Preview)

- Wire Zhihu and Tieba in the adapter (same pattern as XHS)
- Restore the real Filter agent (batch LLM classification)
- Connect `mcp_client.py` lifecycle properly (context managers, not fire-and-forget)
- Redis cache for identical queries
- First blog post in Chinese

See main roadmap in the README.