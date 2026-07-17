# MediaCrawler Setup Guide

> **Time required**: ~30–60 min for first-time setup  
> **Difficulty**: Medium (requires a Chinese platform account)

MediaCrawler is a Playwright-based browser crawler. It logs in as a real user and scrapes
platform data. You need to provide authentication (cookies or a QR code scan) for each platform.

---

## 1. Add MediaCrawler as a Git Submodule

```bash
cd green-flags
git submodule add https://github.com/NanmiCoder/MediaCrawler third_party/MediaCrawler
git submodule update --init --recursive
```

## 2. Install Dependencies

```bash
# Install MediaCrawler's Python requirements
cd third_party/MediaCrawler
pip install -r requirements.txt

# Install Playwright and its Chromium browser
pip install playwright
playwright install chromium
```

## 2b. First-run browser setup (macOS)

MediaCrawler’s default config uses CDP mode and may try to connect to Chrome on port 9222. For first-time QR login, edit `third_party/MediaCrawler/config/base_config.py`:

```python
CDP_CONNECT_EXISTING = False
```

Install Playwright Chromium with the same Python you use for `main.py`:

```bash
cd third_party/MediaCrawler
python3.11 -m playwright install chromium
```

---

## 3. Platform Authentication

MediaCrawler supports three login modes. **QR code login is the easiest for first-time setup.**

### Mode A — QR Code Login (Recommended for setup)

Run MediaCrawler's built-in login flow. It opens a real browser and shows a QR code.

```bash
cd third_party/MediaCrawler

# For Xiaohongshu (XHS):
python main.py --platform xhs --lt qrcode --type search --keywords "test"

# For Zhihu:
python main.py --platform zhihu --lt qrcode --type search --keywords "test"

# For Tieba:
python main.py --platform tieba --lt qrcode --type search --keywords "test"
```

Scan the QR code with the corresponding app on your phone. After login succeeds,
MediaCrawler saves your browser session cookies. These persist in the browser data dir.

Green Flags can actively distinguish a configured credential from a session
that the platform still accepts:

```bash
cd green-flags
uv run python -m greenflags auth status --platforms xhs,zhihu,tieba,weibo
```

This check never opens a QR prompt. To refresh a rejected session deliberately:

```bash
uv run python -m greenflags auth login xhs
```

Normal `greenflags ask` runs perform the same active check after the report
cache misses. The CLI offers QR recovery; API requests return an
`auth_required` event so unattended servers never block waiting for a scan.

**Why a new Chrome window opens every run (and when you still need QR):**

With `CDP_CONNECT_EXISTING = False`, MediaCrawler launches a fresh Chrome window on each run. That is expected — login reuse comes from the saved profile on disk, not from reusing the same window.

Login is stored in **`browser_data/cdp_xhs_user_data_dir/`** (CDP / Google Chrome). Do not confuse it with **`browser_data/xhs_user_data_dir/`**, which is only used if CDP fails and the crawler falls back to Playwright Chromium — a separate profile, so QR login there does not carry over to CDP mode.

If `pong()` is `False` every time and you must scan QR on every run, common causes are:

1. **CDP startup failing** — Chrome’s debug port can open before `/json/version` is ready (HTTP 502), triggering Playwright fallback with an empty profile. This repo adds a proper CDP readiness wait to reduce that.
2. **Logging in during fallback** — If you see Playwright **Chromium** (not Google Chrome), you are in the fallback profile. Prefer fixing CDP so login stays in `cdp_xhs_user_data_dir`.
3. **Expired session** — XHS sessions expire after days/weeks; scan QR again when that happens.

After one successful QR login in **CDP mode** you should see `Login state result: True` on the next run without scanning.

### Mode B — Cookie String (Recommended for .env config)

1. Log in to the platform in your regular Chrome browser
2. Open DevTools (`F12`) → Application → Cookies
3. Find and copy the cookie string for the platform domain

| Platform | Cookie domain | Key cookies to look for |
|---|---|---|
| Xiaohongshu | `.xiaohongshu.com` | `web_session`, `a1`, `webId` (first unnamed column in DevTools is usually `a1`) |
| Zhihu | `.zhihu.com` | `z_c0`, `_zap` |
| Tieba | `.baidu.com` | `BDUSS`, `BAIDUID` |

4. Paste into `.env` on **one line**, wrapped in **single quotes** (cookie values contain `=`):

```bash
MEDIACRAWLER_XHS_COOKIE='web_session=abc123; a1=def456; ...'
MEDIACRAWLER_ZHIHU_COOKIE='z_c0=xxx; d_c0=yyy; _zap=zzz; ...'
MEDIACRAWLER_TIEBA_COOKIE='BDUSS=xxx; STOKEN=yyy; TIEBAUID=zzz; ...'
```

Without quotes, parsers treat the first `=` after the variable name as the end of the value (`BDUSS` only). A truncated or unclosed quote on one line can break parsing for every cookie below it.

### Mode C — Phone + Password (Not recommended)

Platforms often trigger CAPTCHAs or rate-limit phone login attempts.
Stick to QR code or cookie mode.

---

## 4. Verify It Works

After authentication, run a quick test search via MediaCrawler directly:

```bash
cd third_party/MediaCrawler

# Test XHS search
python main.py --platform xhs --lt cookie --type search --keywords "日本签证避雷" --start 1

# Expected: posts saved under third_party/MediaCrawler/data/xhs/jsonl/
# (default SAVE_DATA_OPTION=jsonl — not CSV, and not green-flags/data/ at repo root)
```

If you see posts being fetched, your setup is working.

---

## 5. Configure Green Flags to Use MediaCrawler

The MCP adapter at `mcp-server/src/media_crawler_mcp/adapters/mediacrawler_adapter.py`
imports from `third_party/MediaCrawler` automatically. No extra config needed beyond the
`.env` variables above.

**Phase 2 task**: Wire the adapter's `_raw_search`, `_raw_post_detail`, and `_raw_get_comments`
methods to call the actual MediaCrawler crawlers. See the `TODO (Phase 2)` comments in the adapter file.

---

## 6. Common Issues

### "No module named 'playwright'"
```bash
pip install playwright && playwright install chromium
```

### QR code expires before scan
The QR code times out in ~20 seconds. Have your phone app ready before running the command.

### "403 Forbidden" after login
Your cookie has expired. Repeat the QR code or cookie extraction step.

### XHS: posts fetched but no content (blank `desc`)
Xiaohongshu requires a logged-in session to see full post content.
Make sure your `web_session` cookie is valid and not expired.

### Rate limit errors from the platform
MediaCrawler's default delays should prevent this. If you see rate limits, increase
`PER_PLATFORM_DELAY_SECONDS` in your `.env` (try `5` instead of `3`).

---

## 7. Cookie Refresh Schedule

| Platform | Cookie lifetime | How to refresh |
|---|---|---|
| Xiaohongshu | 7–30 days | Re-run QR code login |
| Zhihu | 30+ days | Re-extract from browser |
| Tieba | 30–90 days | Re-extract from browser |

---

## 8. Legal Reminder

- Only use these cookies with your **own accounts**
- Only run on **your own machine**
- Do **not** store or redistribute crawled content
- Respect each platform's rate limits (`PER_PLATFORM_DELAY_SECONDS=3` minimum)
