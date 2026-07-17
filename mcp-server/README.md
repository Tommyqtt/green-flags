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
| `check_auth` | Actively validate one platform session without prompting |
| `login_qrcode` | Open an explicit QR login and validate the saved session |

## Claude Desktop Setup

Add to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "media-crawler": {
      "command": "python",
      "args": ["-m", "media_crawler_mcp.server"],
      "cwd": "/path/to/green-flags/mcp-server"
    }
  }
}
```

## Setup

From the repo root, install **all** MediaCrawler deps into the same uv venv (required for crawls — `cv2`, `aiomysql`, `pandas`, etc.):

```bash
./scripts/install_mediacrawler_deps.sh
# same as: uv pip install -r third_party/MediaCrawler/requirements.txt
```

Use the script (not a partial `uv sync --extra`) so you get the full `requirements.txt` without version gaps.

See [`../docs/mediacrawler-setup.md`](../docs/mediacrawler-setup.md) for cookie/login setup.

## Compliance

- Rate limit: 1 request / 3s per platform (enforced in code)
- Author IDs are SHA-256 hashed before being returned
- Non-commercial use only (MediaCrawler dependency)
