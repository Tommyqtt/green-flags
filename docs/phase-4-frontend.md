# Phase 4 — Frontend & Polish Guide

> **Goal:** A non-developer friend can open the local app, type a Chinese query, watch the agent think in real time, and read a cited report — and "get it" within one minute. Replace the Phase 1–3 Streamlit app with a Next.js 14 streaming chat UI.
> **Duration:** Weeks 9–10
> **You write:** ~85% of the frontend. The backend SSE contract already exists and is frozen — you are building a client for it, not redesigning the protocol.

---

## What Phase 4 Builds (and What It Skips)

| Included | Deferred to later |
| --- | --- |
| Next.js 14 (App Router) streaming chat | Auth / accounts (non-goal) |
| Live thinking-trace panel | Mobile-first design (responsive is enough) |
| Citation hover cards + anchored report renderer | Server-side rendering of history |
| `/api/chat` SSE proxy route | Hosted deployment (local-only, by license) |
| Demo mode (cached sample queries) | i18n beyond Chinese-first UI |
| 5-minute demo video + final diagrams | PulseMCP / blog launch (Phase 5) |

**The Phase 4 data flow (the SSE contract is fixed):**

```text
Browser (Next.js)
   │  POST /api/chat  (proxy route)
   ▼
Next.js route handler  app/api/chat/route.ts
   │  forwards to FastAPI
   ▼
FastAPI  POST /api/chat  → text/event-stream
   │  agent_start · plan · tool_result · reflection · token · final_report · [DONE]
   ▼
React renders trace + report as events arrive
```

> **The backend is already built.** `backend/src/greenflags/api/chat.py` streams SSE today, and the Streamlit app (`frontend/app.py`) is a working reference consumer. Phase 4 is a *port*, not a new protocol. When in doubt about an event's shape, read how `frontend/app.py` handles it.

---

## Prerequisites

- Phase 3 complete: eval numbers are stable and documented.
- Backend runs as an API server:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
uv run python -m greenflags serve   # FastAPI on :8000
curl -s localhost:8000/api/health | jq
```

- Node 20+ and pnpm (or npm) installed.

### Conventions (read once)

| Topic | Use this | Avoid |
| --- | --- | --- |
| SSE event contract | The types emitted by `api/chat.py` (`agent_start`, `plan`, `tool_result`, `reflection`, `token`, `final_report`) | Inventing new event types the backend never sends |
| Reference consumer | `frontend/app.py` (Streamlit) — already maps every event | Guessing payload shapes |
| Frontend ↔ backend | Browser → Next.js route handler → FastAPI (proxy) | Calling FastAPI directly from the browser (CORS, leaks backend URL) |
| Streaming | `ReadableStream` + `EventSource`-style parse of `data: …\n\n` | Buffering the whole response then rendering |
| Citations | Never render a claim without its `url` + `author_pseudonym` | Free-text claims with no source |
| Legal | Disclaimer visible on first paint; demo mode default for recruiters | Any "deploy" button |

**Core invariant:** Show your work. The thinking-trace is not decoration — it is the trust mechanism. Every section in the report renders its citations or it does not render.

---

## Step 1 — Read the SSE Contract You Must Consume

Before scaffolding anything, pin down exactly what the backend emits. From `api/chat.py`, each line is `data: {json}\n\n`, terminated by `data: [DONE]`:

| `type` | `payload` | Render as |
| --- | --- | --- |
| `agent_start` | `{ "name": "planner\|searcher\|filter\|synthesizer\|reflector" }` | "📋 Planner is running…" pill |
| `plan` | `{ "keyword_groups": [{ "angle", "keywords": [...] }] }` | "→ Keywords: 避雷, 踩坑…" |
| `tool_result` | `{ "posts": int, "comments": int }` | "✓ Found 18 posts, 92 comments" |
| `reflection` | `{ "score": float, "is_sufficient": bool, "gaps": [...] }` | "Reflection 0.82 — ✅ sufficient" |
| `token` | `{ "text": "…" }` | stream markdown into report area |
| `final_report` | full `Report` JSON (`title`, `summary`, `sections[]`) | structured report |
| `error` | `{ "message": "…" }` | error toast |

Additional current events/fields:

| `type` / field | Meaning |
| --- | --- |
| `auth_required` | Platform login/session must be refreshed before crawl can run. Payload includes `platforms`, `login_endpoint_template`, and `workspace`. |
| `payload.workspace` | Present on `auth_required` and `final_report`; includes `session_id`, `topic_id`, and `run_id`. Persist `topic_id` and send it back as `options.topic_id` for follow-up questions on the same 避雷 idea. |

```bash
# Watch the raw stream once, by hand, so you trust the shapes:
curl -N -s -X POST localhost:8000/api/chat \
  -H 'content-type: application/json' \
  -d '{"query":"我想避雷办理日本签证","options":{"platforms":["xhs"]}}'
```

**Learn:** A frontend that assumes payload shapes the backend never sends will silently render nothing. The five minutes spent watching `curl -N` saves an afternoon of "why is the trace empty."

**Exit check:** You can name every event type and its payload keys without opening the React code.

---

## Step 2 — Scaffold the Next.js App

```bash
cd ~/Desktop/green-flags/frontend
# Keep the Streamlit app.py for reference; create the Next app alongside it
pnpm create next-app@latest web --ts --app --tailwind --eslint --src-dir=false --import-alias "@/*"
cd web
pnpm add ai           # Vercel AI SDK (optional helpers)
```

Target structure (from the spec, §5):

```text
frontend/web/
├── app/
│   ├── layout.tsx
│   ├── page.tsx                 # main chat page
│   ├── api/chat/route.ts        # proxy → FastAPI SSE
│   └── components/
│       ├── ChatWindow.tsx
│       ├── ThinkingTrace.tsx
│       ├── CitationCard.tsx
│       └── ReportRenderer.tsx
└── public/
```

**Exit check:** `pnpm dev` serves a blank page on :3000 with no build errors.

---

## Step 3 — Build the SSE Proxy Route

The browser must not call FastAPI directly (CORS + backend URL leak). Proxy through a Next.js route handler that forwards the stream verbatim.

**File:** `app/api/chat/route.ts`

```ts
export const runtime = "nodejs";

export async function POST(req: Request) {
  const body = await req.text();
  const backend = process.env.BACKEND_URL ?? "http://localhost:8000";
  const upstream = await fetch(`${backend}/api/chat`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body,
  });
  // Pipe the SSE stream straight through — do not buffer.
  return new Response(upstream.body, {
    headers: {
      "content-type": "text/event-stream",
      "cache-control": "no-cache",
      "x-accel-buffering": "no",
    },
  });
}
```

**Learn:** Passing `upstream.body` (a `ReadableStream`) directly preserves streaming. The moment you `await upstream.text()`, you lose the live trace and the user stares at a spinner for 60s.

**Exit check:** `curl -N localhost:3000/api/chat -d '{...}'` streams the same events as the FastAPI endpoint.

---

## Step 4 — Parse the Stream on the Client

SSE frames arrive as `data: {json}\n\n`. Parse incrementally with a buffer; dispatch each event into React state.

```ts
async function runQuery(payload: ChatPayload, on: (e: AgentEvent) => void) {
  const res = await fetch("/api/chat", { method: "POST", body: JSON.stringify(payload) });
  const reader = res.body!.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    const frames = buf.split("\n\n");
    buf = frames.pop() ?? "";            // keep the partial frame
    for (const frame of frames) {
      const line = frame.replace(/^data: /, "");
      if (line === "[DONE]") return;
      try { on(JSON.parse(line)); } catch { /* ignore keep-alives */ }
    }
  }
}
```

**Exit check:** Console-logging `on(e)` prints `agent_start`, `tool_result`, `final_report` in order as a query runs.

---

## Step 5 — ThinkingTrace Component

Render `agent_start`, `plan`, `tool_result`, and `reflection` events as a live, collapsible timeline. Match the Streamlit reference's iconography so the two stay recognizable:

| Agent | Icon |
| --- | --- |
| planner | 📋 |
| searcher | 🔍 |
| filter | 🧹 |
| synthesizer | ✍️ |
| reflector | 🪞 |

- Default expanded while running; auto-collapse on `final_report`.
- Show reflection verdict prominently: `🔄 Looping (gaps: …)` vs `✅ Sufficient` — the loop is the headline feature; make it visible.

**Learn:** "Show your work" is a UX principle *and* a portfolio principle. The trace is what makes a recruiter believe there are five agents and a reflection loop, not one prompt.

**Exit check:** Running a query shows agents lighting up in sequence; a query that loops shows the reflector firing twice.

---

## Step 6 — ReportRenderer + CitationCard

Render the `final_report` payload (`Report` schema): title, summary, then sections sorted with `high` risk first.

Per section:
- Risk pill: `🔴 high / 🟡 medium / 🟢 low`.
- `description`, then `recommended_action`.
- Citations as **CitationCard**s: platform icon (📕 xhs / 💙 zhihu / 🟦 tieba / 📺 bilibili), `excerpt` as a blockquote, `author_pseudonym` linking to `url`, optional `👍 upvotes`.

**Hard rules (from the spec, "cite or die"):**
- A section with zero citations renders a visible "no sources" warning — never a confident claim with no backing.
- Links open in a new tab; `author_pseudonym` only, **never** a real name.
- Citation cards anchor-link from inline references so a reader can jump claim → source.

**Exit check:** Every rendered claim is traceable to a clickable XHS/Zhihu URL with a verbatim quote.

---

## Step 7 — Demo Mode (for Recruiters)

Live crawling takes 1–3 minutes and needs a logged-in session — useless when a recruiter clicks your link. Ship a **demo mode** that replays cached sample queries instantly.

- Add `NEXT_PUBLIC_DEMO_MODE=true`. In demo mode, the query box offers 3–4 canned queries; selecting one streams a saved SSE transcript from `public/demo/*.ndjson` instead of hitting the backend.
- Capture transcripts once from a real run (`curl -N … > public/demo/jp-visa.ndjson`), so the demo shows *real* data and *real* trace timing.
- Keep the legal disclaimer banner visible in every mode.

**Learn:** Demo mode is the difference between "here's my GitHub, go install Docker and log into Xiaohongshu" and "click this, watch it work." For a portfolio, the second one wins every time.

**Exit check:** With the backend **off**, demo mode still streams a trace and renders a cited report end-to-end.

---

## Step 8 — Polish, Diagrams, and the Demo Video

### 8a — Visual polish
- Streaming-first: something on screen within 1s of submit (the planner pill).
- Single-column responsive; readable on a laptop, not broken on a phone.
- Chinese-first copy; the disclaimer prominent.

### 8b — Final architecture diagrams
Produce clean diagrams (Excalidraw or Mermaid) for `docs/images/`: the 5-agent graph with the reflection loop, and the MCP boundary. These go in the README and the blog posts.

### 8c — Demo video (5–8 min)
Script: problem hook (ChatGPT can't read XHS comments) → type a query → narrate the trace as agents fire → show the reflection loop catching a gap → open a citation and show the real XHS post. Record at 1080p; this is a Phase 5 asset.

**Exit check:** A non-developer watches the video (or clicks demo mode) and can explain what the app does in one sentence.

---

## Step 9 — Wire It into docker-compose

Add the Next.js app to `docker-compose.yml` so the whole stack is one command. Keep `BACKEND_URL` pointing at the backend service name.

```bash
docker compose up -d        # redis, qdrant, backend, frontend
open http://localhost:3000
```

**Exit check:** `docker compose up -d` brings up a working app at :3000 with the backend reachable.

---

## Debugging Playbook

### Trace is empty but the report eventually appears
You buffered the stream (`await res.text()`) or the proxy awaited the body. Pipe `upstream.body` through; parse incrementally (Step 4).

### Events arrive but nothing renders
Payload-shape mismatch. Diff your handler against `frontend/app.py` — it already maps every event correctly. The backend contract is the source of truth, not your assumptions.

### CORS errors in the browser console
You called FastAPI directly. All browser traffic must go through the Next.js `/api/chat` proxy route.

### `final_report` never arrives
The backend errored mid-stream (look for an `error` event) or the graph raised. Check backend logs; the SSE `finally` block still emits `[DONE]`, so a clean `[DONE]` with no `final_report` means the run failed upstream.

### Report renders but citations are missing
The Synthesizer produced sections without citations (a Phase 3 quality issue, not a frontend bug). The UI should *surface* this with a warning, not hide it — that visibility is the point.

---

## Phase 4 Exit Criteria

- Next.js app streams the live thinking-trace as agents fire.
- The reflection loop is visible in the UI when it triggers.
- The report renders with risk-tiered sections and clickable, quoted citations.
- Sections with no citations show a warning rather than an unbacked claim.
- Demo mode works with the backend **off**.
- `docker compose up -d` serves the full stack.
- A 5–8 minute demo video exists.
- Final architecture diagrams are in `docs/images/`.

---

## Portfolio Deliverables

- Live (local) Next.js app + demo mode for recruiters.
- Demo video (Bilibili + optional YouTube).
- Clean architecture diagrams for README and blog.
- A short note: *"为什么 Agent 产品一定要把'思考过程'画出来"* (transparency = trust).

---

## What Comes Next

Phase 5 is launch: README polish, publish `media-crawler-mcp` to PulseMCP, three blog posts, and distribution (LinkedIn, Bilibili, Hacker News). The product is built — Phase 5 makes people see it.
