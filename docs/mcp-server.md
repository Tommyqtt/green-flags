# MCP Server Reference — media-crawler-mcp

## Transport

| Mode | Config | Use case |
|---|---|---|
| `stdio` | `MCP_TRANSPORT=stdio` | Claude Desktop, Cursor, local agents |
| `sse` | `MCP_TRANSPORT=sse` | Docker compose, HTTP clients |

## Tool Catalog

### `search_xhs`
Search Xiaohongshu (Little Red Book) posts.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `keyword` | `str` | required | Chinese search term |
| `limit` | `int` | `20` | Max posts (1–50) |
| `sort` | `"general"\|"latest"\|"hot"` | `"general"` | Ranking mode |

Returns: `list[Post]`

---

### `search_zhihu`
Search Zhihu answers and articles.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `keyword` | `str` | required | Chinese search term |
| `limit` | `int` | `20` | Max items (1–50) |
| `content_type` | `"answer"\|"article"` | `"answer"` | Content type |

Returns: `list[ZhihuItem]`

---

### `search_tieba`
Search Baidu Tieba threads.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `keyword` | `str` | required | Chinese search term |
| `limit` | `int` | `20` | Max posts (1–50) |

Returns: `list[Post]`

---

### `search_bilibili`
Search Bilibili videos (metadata + comments, no video download).

| Parameter | Type | Default | Description |
|---|---|---|---|
| `keyword` | `str` | required | Chinese search term |
| `limit` | `int` | `10` | Max videos (1–20) |

Returns: `list[BiliVideo]`

---

### `get_post_detail`
Fetch full content of a post on any platform.

| Parameter | Type | Description |
|---|---|---|
| `platform` | `str` | `"xhs"`, `"zhihu"`, `"tieba"`, or `"bilibili"` |
| `post_id` | `str` | Post ID from a search result |

Returns: `Post | null`

---

### `get_comments` ⭐ Highest-value tool
Fetch comments for a post. Comment sections contain the most candid user experiences.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `platform` | `str` | required | Platform name |
| `post_id` | `str` | required | Post ID |
| `limit` | `int` | `50` | Max comments (1–100) |

Returns: `list[Comment]`

---

### `health_check`
Check which platforms are available.

Returns: `{"status": "ok", "platforms": {"xhs": "ok", "zhihu": "ok", ...}}`

## Compliance Guardrails

All enforced **at code level**, not just convention:

- Rate limit: 1 request / 3s per platform (asyncio.Lock)
- Concurrency: max 2 platforms in parallel
- PII: author IDs are SHA-256 hashed before returning — raw IDs never exposed
- Cache TTL: 24h max, then re-fetch
- Error mode: returns `[]` + logs on failure, never throws to caller
