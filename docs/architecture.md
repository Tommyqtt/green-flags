# Architecture — Green Flags Agent

> Living document. The historical full spec remains in `../AvoidPit-Agent-SPEC.md`.

## System Diagram

```text
User (Browser / CLI)
        │ HTTP/SSE
        ▼
Frontend: Streamlit now, Next.js later
        │ POST /api/chat
        ▼
FastAPI Backend
        │
        ├─ Research Workspace (SQLite)
        │    sessions · topics · messages · runs · evidence excerpts · reports
        │
        ▼
LangGraph Multi-Agent Orchestrator

clarifier → planner → searcher → web_searcher → filter → embedder → synthesizer → reflector
              ▲                                                             │
              └────────────── should_loop, with prior topic context ────────┘

        │ MCP protocol (stdio / SSE)
        ▼
media-crawler-mcp
        │
        ▼
MediaCrawler / Playwright
```

Supporting services:

| Component | Role |
|---|---|
| SQLite workspace | Durable local sessions, topics, turns, research runs, report artifacts, and short evidence excerpts |
| Redis | 24h report cache |
| Qdrant | Comment embeddings and dedup/retrieval payloads tagged by session/topic/run |
| LangSmith / logs | LLM and agent observability |

## Data Flow

```text
user_query
  └→ [Workspace] create/load session + topic, save user turn, load prior evidence context
  └→ [Cache check] return cached report if present, still save turn/run artifact
  └→ [Clarifier] identify missing details and assumed scope
  └→ [Planner] SearchPlan informed by query + prior topic evidence + reflection gaps
  └→ [Searcher] RawCorpus from MCP crawler tools
  └→ [Web Searcher] WebCorpus for official/process evidence when needed
  └→ [Filter] FilteredCorpus
  └→ [Embedder] semantic dedup, Qdrant payload upsert
  └→ [Synthesizer] Report with UGC citations and separate web citations
  └→ [Reflector] sufficient? loop to Planner if not
  └→ [Workspace] save plan, evidence snapshot, report payload, assistant turn
  └→ stream final report
```

## Research Workspace

The workspace makes Green Flags session-first instead of one-shot only. A broad chat like `留学中介怎么避雷` creates a topic. Follow-up turns such as `重点看看退款条款` reuse prior topic evidence and save new crawled posts/comments under the same topic.

Tables are local SQLite:

| Table | Purpose |
|---|---|
| `sessions` | One chat workspace |
| `topics` | A research idea inside a session |
| `messages` | User/assistant turns |
| `runs` | Each graph/crawl/report execution |
| `evidence_items` | Post/comment/web metadata, hashes, and retained excerpts |

Retention defaults to `WORKSPACE_EVIDENCE_RETENTION=excerpt`, which stores metadata plus short local excerpts for follow-up context. Set `metadata` to keep hashes/URLs/metadata only. The workspace is local-only and does not change the project’s non-commercial/non-redistribution constraint.

## Key Design Decisions

### Why Add Workspace Persistence?

The old flow treated each `/api/chat` request as a fresh research job, with only LangGraph thread memory and report audit files. The workspace promotes the conversation/topic to the durable object, so later questions can deepen the same pitfall idea and attach new evidence to previous findings.

### Why Not Implement a Correlation/Risk Matrix Now?

The current refactor is limited to persistent research sessions, saved evidence, and follow-up-aware crawling/synthesis. Matrix-style analytics are deliberately out of scope for this pass.

### Why MCP Crawler Layer?

The backend never imports MediaCrawler directly. It calls normalized MCP tools, which keeps crawler/platform code reusable and easier to demonstrate independently.

### Why Separate UGC and Web Evidence?

UGC comments/posts capture lived experience. Web evidence captures official rules, policies, and process constraints. The schema and report renderer keep those citation types separate so anecdotes do not become policy claims.
