# MCP Server Reference — `media-crawler-mcp`

> Public contract for the Green Flags crawler MCP server.  
> **Rule:** Backend agents call MCP tools only. MediaCrawler is imported **only** inside `mediacrawler_adapter.py`.

**Package:** `mcp-server` (`media-crawler-mcp`)  
**Entrypoint:** `uv run media-crawler-mcp` or `uv run python -m media_crawler_mcp.server`  
**Source:** `mcp-server/src/media_crawler_mcp/`

---

## Implementation status (Phase 2 start)

Use this table before trusting a tool in production or demos.

| Tool | Registered | Adapter wired | Notes |
| --- | --- | --- | --- |
| `search_xhs` | Yes | **Yes** | Single keyword → one browser session |
| `search_xhs_batch` | Yes | **Yes** | Multiple keywords → one browser session (preferred for agents) |
| `get_xhs_post_detail` | Yes | **No** (stub) | Alias for XHS `get_post_detail`; implement in Phase 2 Step 3 |
| `search_zhihu` / `search_zhihu_batch` | Yes | **Yes** | Browser-backed keyword search |
| `search_tieba` / `search_tieba_batch` | Yes | **Yes** | Browser-backed keyword search |
| `search_weibo` / `search_weibo_batch` | Yes | **Yes** | Browser-backed keyword search |
| `search_bilibili` | Yes | **No** | Returns `[]` |
| `get_post_detail` | Yes | **No** (stub) | Returns `null` for all platforms |
| `get_comments` | Yes | **Yes** | XHS, Zhihu, Tieba, and Weibo detail-comment crawl |
| `check_auth` | Yes | **Yes** | Active platform `pong()` or configured-only inspection |
| `login_qrcode` | Yes | **Yes** | Explicit visible QR flow followed by active validation |
| `health_check` | Yes | **Yes** | Lightweight configured/session-file readiness; does not actively probe |

**Phase 2 goal:** Move every row to “Adapter wired” for XHS first (`get_comments`, `get_post_detail`), then Zhihu/Tieba search, then truthful `health_check`.

---

## Transport

| Mode | Env | Use case |
| --- | --- | --- |
| `stdio` | `MCP_TRANSPORT=stdio` (default) | Claude Desktop, Cursor, Green Flags backend subprocess |
| `sse` | `MCP_TRANSPORT=sse`, `MCP_SSE_PORT=8001` | HTTP clients, docker-compose |

**Stdio invariant:** JSON-RPC only on **stdout**. All logs go to **stderr** (`_configure_stdio_logging()` in `server.py`). Never `print()` debug output in tool code.

**Green Flags backend:** `backend/src/greenflags/tools/mcp_client.py` spawns the MCP server with `stdio` and passes crawler env vars (`MEDIACRAWLER_*`) into the subprocess.

---

## Environment variables (MCP subprocess)

These are read by the adapter (`mediacrawler_adapter.py`) and/or the MCP client when spawning the server.

| Variable | Default | Effect |
| --- | --- | --- |
| `MCP_TRANSPORT` | `stdio` | `stdio` or `sse` |
| `MCP_SSE_PORT` | `8001` | SSE listen port |
| `PER_PLATFORM_DELAY_SECONDS` | `3` | Sleep after each locked adapter call (rate limit) |
| `MEDIACRAWLER_HEADLESS` | `false` | Browser headless; forced `false` when login type is QR |
| `MEDIACRAWLER_MAX_KEYWORDS_PER_RUN` | `0` | `0` = batch all keywords; `1` = debug single keyword |
| `MEDIACRAWLER_MAX_POSTS_PER_KEYWORD` | `0` | `0` = use caller/planner limit; positive values cap each keyword crawl/readback |
| `MEDIACRAWLER_COMMENTS_DURING_SEARCH` | `false` | If true, XHS fetches comments during keyword search; slower but avoids later detail sessions |
| `MEDIACRAWLER_FETCH_COMMENTS_TOP_N` | `0` | Backend comment fan-out after search; `0` skips it for smoke runs |
| `MEDIACRAWLER_MAX_COMMENTS_PER_NOTE` | `20` | Comment limit when comment fetching is enabled |
| `MEDIACRAWLER_XHS_COOKIE` | empty | If set → cookie login; else QR login on first run |
| `MEDIACRAWLER_ZHIHU_COOKIE` | empty | Phase 2 — Zhihu auth |
| `MEDIACRAWLER_TIEBA_COOKIE` | empty | Phase 2 — Tieba auth |
| `MEDIACRAWLER_WEIBO_COOKIE` | empty | Weibo auth |

Cookies and Playwright user data live under repo `data/` (gitignored). See `docs/mediacrawler-setup.md`.

---

## Shared return types

All search/detail tools return **sanitized JSON dicts** (not Pydantic models). Shapes mirror `backend/src/greenflags/schemas.py` so the backend can parse them into `Post` / `Comment`.

### `Post`

Normalized post or thread/video metadata.

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `platform` | `str` | yes | `"xhs"` \| `"zhihu"` \| `"tieba"` \| `"bilibili"` |
| `post_id` | `str` | yes | Platform-native ID (`note_id`, answer id, thread id, `bvid`, etc.) |
| `title` | `str` | yes | Title or first-line summary; may equal truncated `content` |
| `content` | `str` | yes | Body text (`desc` on XHS) |
| `author_pseudonym` | `str` | yes | Display name; `"匿名"` if missing |
| `author_id_hash` | `str` | yes | SHA-256 of platform user id — **raw ids never returned** |
| `upvotes` | `int` \| `null` | no | Likes / voteups / plays (platform-specific) |
| `comment_count` | `int` \| `null` | no | Comment count when known |
| `created_at` | `str` \| `null` | no | ISO-8601 UTC when parsed; often `null` until Phase 2 |
| `url` | `str` | yes | Canonical share or web URL (may be empty string if unknown) |
| `images` | `list[str]` | yes | Image URLs; `[]` if none |

**Platform notes (Phase 2):**

- **XHS:** `post_id` ← `note_id`; `content` ← `desc`; `upvotes` ← `liked_count`.
- **Zhihu:** Map answer/article fields into `Post`; `content_type` is a **search parameter**, not a return field.
- **Tieba:** Thread title + first post body → `title` / `content`.
- **Bilibili:** May later expose `play_count`; until then map to `upvotes` or document an optional extension field in adapter only.

### `Comment`

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `platform` | `str` | yes | Same enum as `Post.platform` |
| `comment_id` | `str` | yes | Platform comment id |
| `parent_post_id` | `str` | yes | Must match `post_id` from search |
| `parent_comment_id` | `str` \| `null` | no | Set for nested replies |
| `content` | `str` | yes | Comment text |
| `author_pseudonym` | `str` | yes | Display name |
| `upvotes` | `int` \| `null` | no | Like count when available |
| `created_at` | `str` \| `null` | no | ISO-8601 when parsed |

### `HealthCheckResult`

| Field | Type | Description |
| --- | --- | --- |
| `status` | `str` | `"ok"` if the server process is healthy |
| `platforms` | `dict[str, str]` | Per-platform readiness (see `health_check` below) |

### Platform status strings (`health_check`)

| Value | Meaning |
| --- | --- |
| `ok` | Tool path exists **and** required auth/session/config is present |
| `unavailable` | Tool path exists but login cookie/session missing |
| `stub` | Registered in MCP but adapter not implemented |
| `error: …` | Unexpected exception during probe |

**Today (Phase 1):** `ping()` only checks that `third_party/MediaCrawler` exists — treat as placeholder until Phase 2 Step 8.

---

## Global behavior (all tools)

### Error handling

| Situation | Tool behavior | Caller should |
| --- | --- | --- |
| Crawler exception | Return `[]` or `null`; log `mediacrawler_*_failed` warning | Treat as empty result, not fatal |
| Missing submodule | Return `[]` / `null`; log `mediacrawler_path_missing` | Fix MediaCrawler submodule / deps |
| Unimplemented platform | Return `[]` / `null`; log `platform_not_yet_implemented` | Skip platform or show user a clear message |
| Invalid args | FastMCP / Python validation error **before** adapter | Fix parameters |

**Never** raise uncaught exceptions to the MCP client for crawler failures.

### Rate limiting & locking

Enforced in `MediaCrawlerAdapter`:

- **Per-platform `asyncio.Lock`:** Only one adapter operation per platform at a time.
- **Post-call delay:** `PER_PLATFORM_DELAY_SECONDS` (default 3s) after each search/detail/comments call.

The **backend** adds separate limits (`MAX_CONCURRENT_MCP_CALLS`, `per_platform_delay_seconds` in `greenflags` config). MCP and backend limits stack.

### PII

- `author_id_hash` = `SHA-256(platform_user_id)` in the adapter.
- Raw `user_id` / `uid` never appear in tool JSON.

### Caching

| Layer | What is cached | TTL |
| --- | --- | --- |
| MCP server | **Nothing** (Phase 2) | — |
| Green Flags backend | Final **report** by query + platforms | `CACHE_TTL_SECONDS` (24h), Redis |

Repeated identical MCP tool calls always hit MediaCrawler unless you add MCP-level cache later.

### Keyword batching (XHS)

| `MEDIACRAWLER_MAX_KEYWORDS_PER_RUN` | Behavior |
| --- | --- |
| `0` | All keywords in one `search_xhs_batch` / planner batch |
| `1` | First keyword only (debug) |
| `N>0` | First N keywords only |

---

## Tool catalog

### `search_xhs`

Search Xiaohongshu notes by one keyword.

| | |
| --- | --- |
| **Purpose** | Keyword search for pitfall / experience posts |
| **Implementation** | **Live** (jsonl readback after `CrawlerFactory` run) |
| **Auth** | `MEDIACRAWLER_XHS_COOKIE` or saved QR session (`LOGIN_TYPE=qrcode`, visible browser) |
| **Typical latency** | 30s–3min (browser crawl) |

**Parameters**

| Name | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `keyword` | `str` | required | non-empty after strip | Chinese search term |
| `limit` | `int` | `20` | clamped to 1–50 | Max posts for this keyword |
| `sort` | `str` | `"general"` | `"general"` \| `"latest"` \| `"hot"` | Maps to MediaCrawler `SORT_TYPE` |

**Returns:** `list[Post]`

**Failure:** `[]` + warning log.

**Sort mapping (adapter):**

| `sort` | MediaCrawler |
| --- | --- |
| `general` | `""` (platform default) |
| `latest` | `time_descending` |
| `hot` | `popularity_descending` |

**Example (conceptual):**

```json
[
  {
    "platform": "xhs",
    "post_id": "65abc...",
    "title": "日本签证避雷",
    "content": "材料千万别...",
    "author_pseudonym": "用户A",
    "author_id_hash": "a3f2...",
    "upvotes": 1200,
    "comment_count": 89,
    "created_at": null,
    "url": "https://www.xiaohongshu.com/explore/65abc...",
    "images": []
  }
]
```

**Agent guidance:** Prefer `search_xhs_batch` when you have multiple keywords from a planner.

---

### `search_xhs_batch`

Search Xiaohongshu for **multiple keywords in one browser session**.

| | |
| --- | --- |
| **Purpose** | Avoid N browser launches for N planner keywords |
| **Implementation** | **Live** |
| **Auth** | Same as `search_xhs` |
| **Used by** | `backend` searcher (`search_xhs_batch` MCP tool) |

**Parameters**

| Name | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `keywords` | `list[str]` | required | deduped, empty dropped; capped by `MEDIACRAWLER_MAX_KEYWORDS_PER_RUN` | Search terms |
| `limit` | `int` | `20` | 1–50 | Max posts **per keyword** |
| `sort` | `str` | `"general"` | same as `search_xhs` | Ranking |

**Returns:** `list[Post]` — union of posts per keyword (each keyword contributes up to `limit` rows from jsonl `source_keyword`).

**Failure:** `[]` if all keywords empty or crawl fails.

**Learn:** MediaCrawler writes `source_keyword` on each jsonl row; the adapter filters lines per keyword then takes the last `limit` rows per keyword.

---

### `get_xhs_post_detail`

XHS-only alias for full note content.

| | |
| --- | --- |
| **Purpose** | Fetch full note when search snippet is truncated |
| **Implementation** | **Stub** → `null` |
| **Auth** | Same as search |

**Parameters**

| Name | Type | Description |
| --- | --- | --- |
| `post_id` | `str` | `post_id` from `search_xhs` / `search_xhs_batch` |

**Returns:** `Post` \| `null`

**Phase 2 work:** Implement via `_raw_post_detail("xhs", …)`; consider merging with generic `get_post_detail` to avoid duplicate tools.

---

### `search_zhihu`

Search Zhihu answers or articles.

| | |
| --- | --- |
| **Purpose** | Long-form pitfall writeups and Q&A |
| **Implementation** | **Stub** (returns `[]`) |
| **Auth** | `MEDIACRAWLER_ZHIHU_COOKIE` or platform login (TBD in MediaCrawler) |

**Parameters**

| Name | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `keyword` | `str` | required | non-empty | Chinese search term |
| `limit` | `int` | `20` | 1–50 | Max items |
| `content_type` | `str` | `"answer"` | `"answer"` \| `"article"` | Zhihu content filter |

**Returns:** `list[Post]` (Zhihu items normalized to `Post`, not a separate `ZhihuItem` type)

**Failure:** `[]` until wired.

**Phase 2 work:** `_configure_zhihu`, jsonl read path, field mapping (`voteup_count` → `upvotes`, etc.).

---

### `search_tieba`

Search Baidu Tieba threads.

| | |
| --- | --- |
| **Purpose** | Forum-style threads and rants |
| **Implementation** | **Stub** (returns `[]`) |
| **Auth** | `MEDIACRAWLER_TIEBA_COOKIE` or session (TBD) |

**Parameters**

| Name | Type | Default | Constraints |
| --- | --- | --- | --- |
| `keyword` | `str` | required | non-empty |
| `limit` | `int` | `20` | 1–50 |

**Returns:** `list[Post]`

**Failure:** `[]` until wired.

---

### `search_bilibili`

Search Bilibili videos (metadata only — **no video download**).

| | |
| --- | --- |
| **Purpose** | Video titles/descriptions and comment threads |
| **Implementation** | **Stub** (returns `[]`) |
| **Auth** | TBD |
| **Priority** | Lower than Zhihu/Tieba in Phase 2 |

**Parameters**

| Name | Type | Default | Constraints |
| --- | --- | --- | --- |
| `keyword` | `str` | required | non-empty |
| `limit` | `int` | `10` | 1–20 (stricter than other platforms) |

**Returns:** `list[Post]` (video metadata normalized to `Post`; optional future `play_count` field)

**Failure:** `[]` until wired.

---

### `get_post_detail`

Fetch full post/content for **any** supported platform.

| | |
| --- | --- |
| **Purpose** | Full body when search results truncate text |
| **Implementation** | **Stub** → `null` for all platforms |
| **Registered in** | `tools/bilibili.py` (shared cross-platform tool) |

**Parameters**

| Name | Type | Constraints | Description |
| --- | --- | --- | --- |
| `platform` | `str` | `"xhs"` \| `"zhihu"` \| `"tieba"` \| `"bilibili"` | Target platform |
| `post_id` | `str` | non-empty | ID from a search result on that platform |

**Returns:** `Post` \| `null`

**Failure:** `null` + warning log.

**Phase 2 order:** XHS first, then Zhihu/Tieba if MediaCrawler exposes detail APIs.

**Overlap:** `get_xhs_post_detail(post_id)` should return the same shape as `get_post_detail("xhs", post_id)` once implemented.

---

### `get_comments` ⭐ Highest-value tool

Fetch comments for a post. Comment sections often contain the most specific pitfall experiences.

| | |
| --- | --- |
| **Purpose** | Candid user experiences, warnings, counter-arguments |
| **Implementation** | **Stub** → `[]` for all platforms |
| **Used by** | Backend searcher (top posts by `comment_count`, default 5 posts × 50 comments) |

**Parameters**

| Name | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `platform` | `str` | required | enum above | Platform |
| `post_id` | `str` | required | non-empty | From search result |
| `limit` | `int` | `50` | 1–100 | Max comments returned |

**Returns:** `list[Comment]`

**Failure:** `[]` (auth failure, comment mode disabled, or stub).

**Phase 2 work (XHS):**

1. Enable MediaCrawler comment fetch for target `note_id` (config flags differ from search-only crawl).
2. Read comment jsonl or in-memory results.
3. Map to `Comment` with correct `parent_post_id`.

**Agent guidance:** Always call after search for top 3–5 posts by `comment_count`, not for every post.

---

### `health_check`

Probe which platforms are ready **without** running a full crawl.

| | |
| --- | --- |
| **Purpose** | Pre-flight for Claude Desktop / ops / debugging |
| **Implementation** | Lightweight only: code path plus configured cookie/saved profile presence |

**Parameters:** none

**Returns:**

```json
{
  "status": "ok",
  "platforms": {
    "xhs": "ok",
    "zhihu": "ok",
    "tieba": "ok",
    "bilibili": "ok"
  }
}
```

The response also includes an `auth` object with configured-only details. Use
`check_auth(platform, active=true)` when the distinction between a present and
platform-accepted session matters. `check_auth` never starts QR login.

Statuses from `check_auth` are `authenticated`, `expired`, `missing`, `stub`,
`probe_failed`, or `configured` for a configured-only check. Use
`login_qrcode(platform)` explicitly to refresh a session; it performs an active
re-probe before returning `authenticated`.

**Failure:** Individual platform keys become `"error: …"`; top-level `status` stays `"ok"` unless the server itself is broken.

---

## Which tool should an agent call?

```text
Planner produced keywords [k1, k2, k3]
        │
        ├─ XHS only, multiple keywords ──► search_xhs_batch(keywords, limit, sort)
        │
        ├─ XHS single keyword ───────────► search_xhs(keyword, limit, sort)
        │
        ├─ Zhihu ────────────────────────► search_zhihu(keyword, limit, content_type)
        │
        ├─ Tieba ────────────────────────► search_tieba(keyword, limit)
        │
        └─ Bilibili ─────────────────────► search_bilibili(keyword, limit)

For each platform, on top 3–5 posts by comment_count:
        └─ get_comments(platform, post_id, limit=50)

If search snippet too short:
        └─ get_post_detail(platform, post_id)   [or get_xhs_post_detail for XHS-only clients]

Before a demo:
        └─ health_check()
```

**Green Flags backend (today):** Searcher only calls `search_xhs_batch` + `get_comments` for XHS; other platforms are skipped via `_MCP_SEARCH_PLATFORMS` until Phase 2 Step 6.

---

## ID conventions (do not mix platforms)

| Platform | `post_id` source | Example `url` |
| --- | --- | --- |
| XHS | `note_id` from jsonl | `https://www.xiaohongshu.com/explore/{note_id}` |
| Zhihu | answer/article id (TBD) | `https://www.zhihu.com/question/.../answer/...` |
| Tieba | thread id (TBD) | `https://tieba.baidu.com/p/{id}` |
| Bilibili | `bvid` or avid (TBD) | `https://www.bilibili.com/video/{bvid}` |

Always pass the **same** `post_id` to `get_comments` / `get_post_detail` that search returned.

---

## Compliance guardrails

Enforced in code (adapter + server), not documentation-only:

| Guardrail | Where | Detail |
| --- | --- | --- |
| Rate limit | Adapter | Per-platform lock + `PER_PLATFORM_DELAY_SECONDS` |
| PII | Adapter | SHA-256 `author_id_hash` only |
| Error isolation | Adapter | Empty results, structlog warnings |
| Stdio hygiene | Server | Logs to stderr only |
| No video binary | Bilibili tool docstring | Metadata + comments only |
| Keyword cap | Adapter | `MEDIACRAWLER_MAX_KEYWORDS_PER_RUN` |

---

## Verification checklist (Step 2 exit)

You have finished the contract when you can answer without opening source:

1. Which tools are live vs stub?
2. Exact `Post` / `Comment` fields the backend expects?
3. What happens on crawler failure (`[]` vs exception)?
4. Why `search_xhs_batch` exists and when to use it?
5. What `health_check` will mean after Phase 2 Step 8 vs today?

**Quick audit command:**

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
rg "platform_not_yet_implemented|TODO \\(Phase 2\\)|return \\[\\]|return None" mcp-server/src/media_crawler_mcp/adapters/mediacrawler_adapter.py
```

---

## Related docs

- Phase 2 build order: `docs/phase-2-engineering.md`
- MediaCrawler login: `docs/mediacrawler-setup.md`
- Backend schemas: `backend/src/greenflags/schemas.py`
- Historical full spec: `AvoidPit-Agent-SPEC.md` §7 (MCP Server Spec)
