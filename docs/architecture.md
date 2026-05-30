# Architecture — Green Flags Agent

> Living document — update as the system evolves.  
> Full spec lives in `../AvoidPit-Agent-SPEC.md` (historical, pre-rename).

## System Diagram

```
User (Browser / CLI)
        │
        │ HTTP/SSE
        ▼
┌─────────────────────────┐
│  Frontend: Streamlit    │  Phase 1–3
│  (Next.js in Phase 4)   │
└─────────────────────────┘
        │ POST /api/chat (SSE)
        ▼
┌─────────────────────────┐
│  FastAPI Backend         │
│  backend/src/greenflags/│
└─────────────────────────┘
        │ invoke
        ▼
┌─────────────────────────────────────────────────────────┐
│  LangGraph Multi-Agent Orchestrator                      │
│                                                          │
│  planner → searcher → filter → synthesizer → reflector  │
│       ▲                                          │       │
│       └──────────── (reflection loop) ───────────┘       │
└─────────────────────────────────────────────────────────┘
        │ MCP protocol (stdio / SSE)
        ▼
┌─────────────────────────┐
│  MCP Server              │
│  mcp-server/             │
│  (FastMCP)               │
└─────────────────────────┘
        │
        ▼
┌─────────────────────────┐
│  MediaCrawler            │
│  (Playwright, headless)  │
└─────────────────────────┘

Supporting:
  Redis    — task queue + 24h response cache
  SQLite   — session log + eval results
  Qdrant   — comment embeddings (Phase 3)
  LangSmith — LLM call tracing
```

## Agent Roles

| Agent | Model | Responsibility |
|---|---|---|
| Planner | deepseek-chat | Query → SearchPlan (keywords × platforms) |
| Searcher | — (MCP calls) | Execute plan, fetch posts + comments |
| Filter | deepseek-chat | Remove ads/spam via LLM classifier |
| Synthesizer | deepseek-chat (dev) / claude-3-5-sonnet (demo) | Corpus → structured report with citations |
| Reflector | deepseek-chat | Evaluate quality, decide whether to loop |

## Data Flow

```
user_query
    └→ [Planner]      → SearchPlan
    └→ [Searcher]     → RawCorpus (posts + comments)
    └→ [Cache check]  → cache hit? return immediately
    └→ [Filter]       → FilteredCorpus
    └→ [Synthesizer]  → Report (with citations)
    └→ [Reflector]    → ReflectionDecision
         ├── sufficient? → stream report to user
         └── gaps found? → loop back to Planner (max 2 iterations)
```

## Key Design Decisions

### Why MCP for the crawler layer?
Makes the crawler reusable by any MCP client (Claude Desktop, Cursor, etc.),
without the agent needing to know Playwright details. Also publishable separately
to PulseMCP marketplace.

### Why LangGraph over a simple ReAct loop?
Cyclic graphs + typed state make the reflection loop clean to implement and debug.
LangGraph's checkpoint support enables future multi-turn conversations.

### Why DeepSeek for most nodes?
Cost: ~¥0.004/1K tokens vs ¥0.05+ for GPT-4. For Planner/Filter/Reflector this
quality trade-off is acceptable. Synthesizer uses Claude in demo mode only.

### Why comments are more valuable than posts
Post bodies are often curated / promotional. Comment sections contain raw user
experiences, including specific pitfall details the post author may not have
mentioned. The Searcher fetches comments for the top 5 posts per keyword.
