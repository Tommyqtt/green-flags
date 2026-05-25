# media-crawler-mcp

> An MCP server exposing Chinese UGC platforms (Xiaohongshu, Zhihu, Tieba, Bilibili) as reusable tools.

Compatible with Claude Desktop, Cursor, Cline, and any MCP-compliant client.

## Tools

| Tool | Description |
|---|---|
| `search_xhs` | Search Xiaohongshu (Little Red Book) posts |
| `search_zhihu` | Search Zhihu answers and articles |
| `search_tieba` | Search Baidu Tieba posts |
| `search_bilibili` | Search Bilibili videos (metadata only) |
| `get_post_detail` | Fetch full content of a specific post |
| `get_comments` | Fetch comments for a post (highest-value data) |
| `health_check` | Check which platforms are available |

## Claude Desktop Setup

Add to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "media-crawler": {
      "command": "python",
      "args": ["-m", "media_crawler_mcp.server"],
      "cwd": "/path/to/avoidpit-agent/mcp-server"
    }
  }
}
```

## Setup

See [`../docs/mediacrawler-setup.md`](../docs/mediacrawler-setup.md) for cookie/login setup.

## Compliance

- Rate limit: 1 request / 3s per platform (enforced in code)
- Author IDs are SHA-256 hashed before being returned
- Non-commercial use only (MediaCrawler dependency)
