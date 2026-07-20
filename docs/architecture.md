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
        │    sessions · topics · messages · runs · evidence · control records
        │
        ▼
Turn Supervisor + Routing Policy
        ├─ introduce_product / clarify ──────────→ chat_reply (no crawl)
        ├─ answer_from_memory / offer_research ──→ chat_reply (no crawl)
        ├─ start_new_session ────────────────────→ ScopeTransition + second decision
        └─ run_research (authorized only)
                 │
                 ▼
ResearchEntryFacade → sealed AuthorizedResearchCommand
                 │
                 ▼
LangGraph specialist research graph (planner entry only)

planner → searcher → web_searcher → filter → embedder → synthesizer → reflector
   ▲                                                                     │
   └──────────────────────── should_loop ────────────────────────────────┘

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
| SQLite workspace | Durable local sessions, topics, turns, research runs, report artifacts, control/correlation/envelope tables, and short evidence excerpts |
| Redis | 24h report cache keyed by session/topic/subject/router/query/platforms |
| Qdrant | Comment embeddings and dedup/retrieval payloads tagged by session/topic/run |
| LangSmith / logs | LLM and agent observability |

## Data Flow

```text
user_query (+ session_id, source_turn_id)
  └→ [Turn envelope] claim durable turn-fp-v1 identity (replay/conflict before side effects)
  └→ [TurnSupervisor] classify: product_help | pitfall_research | contextual_follow_up | …
  └→ [RoutingPolicy] pure action decision with reason codes (fail closed)
  └→ non-research actions: turn_ack → turn_classified → route_decision → chat_reply → [DONE]
       (zero cache/auth/RAG/graph/crawler calls)
  └→ run_research only after concrete subject + opaque grant + facade command:
       ├→ [Workspace] topic/run persistence under owner session
       ├→ [Cache check] return cached report when present
       ├→ [Auth / RAG] scoped to topic_id
       ├→ [Planner → Searcher → Web Searcher → Filter → Embedder → Synthesizer → Reflector]
       └→ stream typed SSE envelope (event_id, sequence, producer/node) then [DONE]
```

CLI `ask --clarify` still runs `clarifier_node` **outside** the research graph as an
optional pre-pass. Chat/API research graphs never include a clarifier node.

## Research Workspace

The workspace makes Green Flags session-first instead of one-shot only. A broad
chat like `留学中介怎么避雷` can create a topic after clarification yields a
concrete subject. Follow-ups answer from topic-filtered memory first; only
explicit expansion or a consumed research-offer correlation may authorize a new
crawl. Product-help and pre-topic clarification persist under a reserved
`__control__` topic excluded from semantic memory.

Tables are local SQLite:

| Table | Purpose |
|---|---|
| `sessions` | One chat workspace |
| `topics` | A research idea inside a session (plus reserved control topic) |
| `messages` | User/assistant turns |
| `runs` | Each graph/crawl/report execution |
| `evidence_items` | Post/comment/web metadata, hashes, and retained excerpts |
| routing control tables | turn envelopes, correlations, scope transitions, route decisions, grants, dispatch |

Retention defaults to `WORKSPACE_EVIDENCE_RETENTION=excerpt`, which stores metadata plus short local excerpts for follow-up context. Set `metadata` to keep hashes/URLs/metadata only. The workspace is local-only and does not change the project’s non-commercial/non-redistribution constraint.

## Key Design Decisions

### Why Is the Research Graph Behind a Typed Supervisor?

The LangGraph topology is a specialist pipeline: once entered, `planner → searcher`
is unconditional. Chat therefore routes through `TurnSupervisor` (hybrid
deterministic + structured LLM classification) and a pure `RoutingPolicy` before
any research side effect. Only an authorized `run_research` decision may obtain
an opaque grant and a sealed `AuthorizedResearchCommand` from
`ResearchEntryFacade`.

This keeps one classifier contract, one pure policy authorization point, and one
facade dispatch boundary. Classification keyword allowlists in the old chat
controller are removed. A small deep-budget keyword hint remains only inside
`build_research_contract` for non-blocking approval UX after research is already
authorized — it does not classify turns or authorize crawls.

### Why Add Workspace Persistence?

The old flow treated each `/api/chat` request as a fresh research job, with only LangGraph thread memory and report audit files. The workspace promotes the conversation/topic to the durable object, so later questions can deepen the same pitfall idea and attach new evidence to previous findings.

### Why Not Implement a Correlation/Risk Matrix Now?

The current refactor is limited to persistent research sessions, saved evidence, and follow-up-aware crawling/synthesis. Matrix-style analytics are deliberately out of scope for this pass.

### Why MCP Crawler Layer?

The backend never imports MediaCrawler directly. It calls normalized MCP tools, which keeps crawler/platform code reusable and easier to demonstrate independently.

### Why Separate UGC and Web Evidence?

UGC comments/posts capture lived experience. Web evidence captures official rules, policies, and process constraints. The schema and report renderer keep those citation types separate so anecdotes do not become policy claims.
