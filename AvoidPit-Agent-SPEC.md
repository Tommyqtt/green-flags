# AvoidPit-Agent — Technical Specification

> **Project codename**: `avoidpit-agent`
> **Tagline**: A Multi-Agent framework for cross-platform Chinese UGC research, powered by LangGraph & MCP.
> **Spec version**: v0.1 (Draft)
> **Last updated**: 2026-05-25

---

## Table of Contents

1. [Project Overview](#1-project-overview)
2. [Goals & Non-Goals](#2-goals--non-goals)
3. [System Architecture](#3-system-architecture)
4. [Tech Stack](#4-tech-stack)
5. [Repository Structure](#5-repository-structure)
6. [Detailed Module Specs](#6-detailed-module-specs)
7. [MCP Server Spec](#7-mcp-server-spec)
8. [Agent Design (LangGraph)](#8-agent-design-langgraph)
9. [Data Schemas](#9-data-schemas)
10. [API Specification](#10-api-specification)
11. [Frontend Spec](#11-frontend-spec)
12. [Evaluation Framework](#12-evaluation-framework)
13. [Observability & Cost Control](#13-observability--cost-control)
14. [Development Roadmap](#14-development-roadmap)
15. [Compliance & Licensing](#15-compliance--licensing)
16. [Resume / Portfolio Deliverables](#16-resume--portfolio-deliverables)
17. [Appendix](#17-appendix)

---

## 1. Project Overview

### 1.1 Problem Statement

Mainstream LLM products (ChatGPT, Perplexity, etc.) have weak coverage on Chinese UGC platforms (Xiaohongshu, Zhihu, Tieba). When Chinese users want to research "pitfalls / things to avoid" before making decisions (visa applications, buying products, choosing medical services, etc.), the truly valuable insights are buried inside comment sections of these platforms — exactly what general-purpose AI cannot access.

### 1.2 Solution

A conversational AI Agent that:
- Accepts natural-language queries like `"我想避雷办理日本签证"`
- Autonomously plans search strategies across multiple Chinese UGC platforms
- Crawls posts and **comments** (the key differentiator) via the open-source `MediaCrawler`
- Filters out promotional / fake content using LLM classifiers
- Synthesizes structured reports with **verbatim quotes** and source links
- Self-evaluates information sufficiency via a reflection loop

### 1.3 Strategic Positioning

This is a **portfolio / résumé project**, NOT a commercial product. Optimization targets:
- ✅ Demonstrate AI Agent engineering depth
- ✅ Showcase MCP protocol mastery (the hottest 2025-2026 keyword)
- ✅ Show full-stack execution: planning → architecture → engineering → docs
- ❌ Not optimizing for revenue, users, or scale

---

## 2. Goals & Non-Goals

### 2.1 Goals

| # | Goal | Success Criterion |
|---|---|---|
| G1 | Build a working Multi-Agent system | End-to-end query → report in < 60s |
| G2 | Ship a standards-compliant MCP Server | Listed on PulseMCP, usable in Claude Desktop |
| G3 | Demonstrate measurable quality | Eval dataset (≥30 queries) with documented metrics |
| G4 | Production-grade engineering | Docker compose, CI/CD, tests, tracing, docs |
| G5 | Public visibility | ≥3 tech blog posts, ≥1 demo video |

### 2.2 Non-Goals

- ❌ Multi-language support beyond Chinese (English summaries are OK, but no en/jp UGC sources)
- ❌ Cross-border platform crawling (Reddit, Twitter — phase 2+ if ever)
- ❌ Public hosted service (license + legal risk; only local self-host)
- ❌ Mobile clients
- ❌ User accounts, billing, multi-tenancy
- ❌ Real-time monitoring (each query is on-demand)

---

## 3. System Architecture

### 3.1 High-Level Diagram

```
┌──────────────────────────────────────────────────────────┐
│                     User (Browser / CLI)                  │
└──────────────────────────────────────────────────────────┘
                            │
                            │ HTTP/SSE
                            ▼
┌──────────────────────────────────────────────────────────┐
│      Frontend: Next.js 14 + Vercel AI SDK (App Router)    │
│  • Chat UI with streaming output                          │
│  • Inline citation rendering                              │
│  • Thinking-trace visualization                           │
└──────────────────────────────────────────────────────────┘
                            │
                            │ /api/chat (SSE)
                            ▼
┌──────────────────────────────────────────────────────────┐
│              FastAPI Backend (Python 3.11+)                │
│  • Async streaming endpoint                                │
│  • Session management (in-memory)                          │
│  • Rate limiting                                           │
└──────────────────────────────────────────────────────────┘
                            │
                            │ invoke
                            ▼
┌──────────────────────────────────────────────────────────┐
│       LangGraph Multi-Agent Orchestrator (core)            │
│                                                            │
│  ┌────────────┐  ┌────────────┐  ┌────────────┐           │
│  │  Planner   │→ │  Searcher  │→ │   Filter   │           │
│  └────────────┘  └─────┬──────┘  └─────┬──────┘           │
│        ▲               │                │                  │
│        │               ▼                ▼                  │
│        │         ┌──────────┐    ┌──────────────┐         │
│        │         │  Cache   │    │ Synthesizer  │         │
│        │         └──────────┘    └──────┬───────┘         │
│        │                                │                  │
│        │                                ▼                  │
│        │                         ┌──────────────┐         │
│        └─────────────────────────│  Reflector   │         │
│                  (loop)          └──────────────┘         │
└──────────────────────────────────────────────────────────┘
                            │
                            │ MCP protocol (stdio / sse)
                            ▼
┌──────────────────────────────────────────────────────────┐
│            MCP Server: media-crawler-mcp                   │
│  Tools:                                                    │
│   • search_xhs(keyword, limit)                             │
│   • search_zhihu(keyword, limit)                           │
│   • search_tieba(keyword, limit)                           │
│   • get_post_detail(platform, post_id)                     │
│   • get_comments(platform, post_id, limit)                 │
└──────────────────────────────────────────────────────────┘
                            │
                            ▼
┌──────────────────────────────────────────────────────────┐
│       MediaCrawler (vendored, non-commercial)              │
│       Playwright-based, headless Chrome                    │
└──────────────────────────────────────────────────────────┘

Supporting Services:
┌──────────────┬───────────────┬──────────────┬─────────────┐
│    Redis     │   SQLite      │   Qdrant     │  LangSmith  │
│ task queue + │ session log + │ embedding    │  tracing    │
│ cache        │ eval results  │ store        │             │
└──────────────┴───────────────┴──────────────┴─────────────┘
```

**2026-07 workspace amendment:** SQLite is now the local research workspace, not only an eval/session log. It stores `sessions`, `topics`, `messages`, `runs`, and `evidence_items` so follow-up questions can reuse prior topic evidence and attach deeper crawls to the same research idea.

### 3.2 Data Flow

```
User query
│
▼
[Workspace] creates/loads session + topic, saves user turn, loads prior evidence context
│
▼
[Planner] → generates search plan: { platforms: [...], keywords: [...], depth: int }
   │
   ▼
[Searcher] (parallel) → calls MCP tools → returns Post + Comment objects
   │
   ▼
[Cache] → checks Redis for recent identical queries (TTL = 24h)
   │
   ▼
[Filter] → LLM classifier removes promotional / spam content
   │
   ▼
[Embedder] → encode + dedup near-duplicate comments via Qdrant
   │
   ▼
[Synthesizer] → groups insights, produces structured report with citations
   │
   ▼
[Reflector] → evaluates sufficiency. If insufficient → loop back to Planner with new keywords
   │
   ▼
[Workspace] saves plan, evidence snapshot, report artifact, assistant turn
   │
   ▼
Final report streamed to user
```

---

## 4. Tech Stack

### 4.1 Core

| Layer | Choice | Justification |
|---|---|---|
| **Language** | Python 3.11+ | Required by MediaCrawler & LangGraph |
| **Agent Framework** | LangGraph | Supports cyclic graphs (reflection loop) |
| **LLM SDK** | LiteLLM | Single interface for OpenAI/Anthropic/DeepSeek |
| **Backend** | FastAPI + Uvicorn | Native async, SSE-friendly |
| **Frontend** | Next.js 14 + Vercel AI SDK | Best DX for streaming chat UIs |
| **MCP SDK** | `mcp` (official Python SDK) | Standard reference impl |
| **Crawler** | MediaCrawler (vendored) | Most mature open-source option |
| **Browser** | Playwright (via MediaCrawler) | Inherited |

### 4.2 Storage & Infra

| Component | Choice | Purpose |
|---|---|---|
| Cache | Redis 7 | Task queue + response cache |
| Session DB | SQLite (dev) / Postgres (prod-ish) | Session + eval logs |
| Vector DB | Qdrant | Comment dedup + semantic search |
| Tracing | LangSmith + OpenTelemetry | LLM call + system tracing |
| Container | Docker + docker-compose | One-command bootstrap |
| CI/CD | GitHub Actions | Test + lint + Docker build |

### 4.3 LLM Tier Strategy

| Tier | Models | Use case |
|---|---|---|
| **Premium** | `claude-3-5-sonnet`, `gpt-4o` | Synthesizer, Reflector (high-stakes) |
| **Standard** | `deepseek-chat`, `qwen-max` | Planner, Filter (medium-stakes) |
| **Cheap** | `deepseek-chat`, `gpt-4o-mini` | Bulk filtering, embedding pre-rank |
| **Embedding** | `bge-large-zh-v1.5` (local) or `text-embedding-3-large` | Comment vectors |

Goal: keep average cost per query < **¥0.20** by routing aggressively.

---

## 5. Repository Structure

```
avoidpit-agent/
├── README.md                       # Project intro, badges, demo gif, quickstart
├── LICENSE                          # Apache-2.0 for your code
├── NOTICE                           # Acknowledge MediaCrawler non-commercial
├── pyproject.toml                   # uv-managed
├── docker-compose.yml               # Full stack: backend, frontend, redis, qdrant
├── .env.example
├── .github/
│   └── workflows/
│       ├── ci.yml                   # lint + test + build
│       └── docker.yml               # publish image on tag
├── docs/
│   ├── architecture.md              # System design (this spec's living version)
│   ├── mcp-server.md                # MCP tool reference
│   ├── agent-prompts.md             # All prompt templates with version history
│   ├── eval-methodology.md          # How evaluation works
│   ├── images/                      # Architecture diagrams (.png / .svg)
│   └── demo.gif
├── backend/
│   ├── pyproject.toml
│   ├── src/avoidpit/
│   │   ├── __init__.py
│   │   ├── main.py                  # FastAPI entrypoint
│   │   ├── config.py                # Pydantic settings, env vars
│   │   ├── api/
│   │   │   ├── chat.py              # /api/chat SSE endpoint
│   │   │   ├── health.py
│   │   │   └── eval.py              # /api/eval for batch runs
│   │   ├── agents/
│   │   │   ├── graph.py             # LangGraph DAG definition
│   │   │   ├── state.py             # GraphState TypedDict
│   │   │   ├── planner.py
│   │   │   ├── searcher.py
│   │   │   ├── filter.py
│   │   │   ├── synthesizer.py
│   │   │   └── reflector.py
│   │   ├── tools/
│   │   │   ├── mcp_client.py        # MCP client wrapper
│   │   │   └── retrievers.py        # Hybrid BM25 + vector
│   │   ├── llm/
│   │   │   ├── factory.py           # LiteLLM wrapper, tier routing
│   │   │   └── prompts/             # .md or .jinja templates per agent
│   │   ├── storage/
│   │   │   ├── redis_client.py
│   │   │   ├── qdrant_client.py
│   │   │   └── sqlite.py
│   │   └── eval/
│   │       ├── runner.py            # Batch eval runner
│   │       ├── judges.py            # LLM-as-judge scoring
│   │       └── datasets/            # JSONL eval sets
│   └── tests/
│       ├── unit/
│       └── integration/
├── mcp-server/                      # Separately publishable
│   ├── pyproject.toml
│   ├── README.md
│   ├── src/media_crawler_mcp/
│   │   ├── __init__.py
│   │   ├── server.py                # FastMCP server
│   │   ├── tools/
│   │   │   ├── xhs.py
│   │   │   ├── zhihu.py
│   │   │   ├── tieba.py
│   │   │   └── bilibili.py
│   │   └── adapters/
│   │       └── mediacrawler_adapter.py
│   └── tests/
├── frontend/
│   ├── package.json
│   ├── next.config.mjs
│   ├── tsconfig.json
│   ├── app/
│   │   ├── layout.tsx
│   │   ├── page.tsx                 # Main chat page
│   │   ├── api/chat/route.ts        # Proxy to backend SSE
│   │   └── components/
│   │       ├── ChatWindow.tsx
│   │       ├── ThinkingTrace.tsx
│   │       ├── CitationCard.tsx
│   │       └── ReportRenderer.tsx
│   └── public/
└── third_party/
    └── MediaCrawler/                # git submodule, untouched
```

---

## 6. Detailed Module Specs

### 6.1 Planner Agent

**Responsibility**: Translate vague user intent into a concrete search plan.

**Input**:
```python
class PlannerInput(BaseModel):
    user_query: str
    previous_attempts: list[SearchPlan] = []  # for reflection loop
    reflection_feedback: str | None = None
```

**Output**:
```python
class SearchPlan(BaseModel):
    refined_intent: str                # "用户想了解办理日本签证的常见踩坑点"
    target_platforms: list[Platform]   # [XHS, ZHIHU, TIEBA]
    keyword_groups: list[KeywordGroup] # multiple semantic angles
    expected_post_count_per_platform: int  # default 20
    expected_depth: Literal["shallow", "deep"]

class KeywordGroup(BaseModel):
    angle: str           # "拒签原因"
    keywords: list[str]  # ["日本签证拒签", "日签被拒"]
```

**Prompt sketch** (full in `docs/agent-prompts.md`):

```
You are a search planner for Chinese UGC research.
Given a user query about "avoiding pitfalls" related to {topic},
generate 3-5 distinct semantic angles, each with 2-4 Chinese keywords
that users actually type on Xiaohongshu/Zhihu (use colloquial terms like
"避雷", "踩坑", "翻车", "血泪", "千万别", etc.).

If reflection_feedback is provided, focus on gaps it identifies.

Output strict JSON matching the SearchPlan schema.
```

**Model**: `deepseek-chat` (cheap, fast, Chinese-native)

---

### 6.2 Searcher Agent

**Responsibility**: Execute the SearchPlan via MCP tools in parallel.

**Behavior**:
- Spawns one async task per (platform, keyword_group) pair
- Calls MCP tools: `search_xhs`, `search_zhihu`, etc.
- For each top-N post, follows up with `get_comments` (highest-leverage data)
- Aggregates everything into `RawCorpus`

**Concurrency**: max 4 parallel MCP calls, each call ≤ 1 req/3s (frequency limit)

**Output**:
```python
class RawCorpus(BaseModel):
    posts: list[Post]
    comments: list[Comment]  # flattened, with parent_post_id
    fetch_metadata: FetchMetadata  # for observability
```

---

### 6.3 Filter Agent

**Responsibility**: Remove noise (ads, spam, low-quality, off-topic).

**Approach**: LLM-based classifier with structured output.

**Schema**:
```python
class FilterDecision(BaseModel):
    item_id: str
    category: Literal["valuable", "promotional", "spam", "off_topic", "low_quality"]
    confidence: float  # 0-1
    reason: str  # one-sentence explanation
```

**Optimization**:
- Batch 20 items per LLM call to amortize cost
- Use `gpt-4o-mini` or `deepseek-chat`
- Pre-filter via heuristics first (length, emoji ratio, link density)

---

### 6.4 Synthesizer Agent

**Responsibility**: Convert filtered corpus → structured report data that can be rendered into the final Markdown artifact.

**Internal output format**:
```python
class Report(BaseModel):
    title: str
    summary: str  # 2-3 sentence TL;DR
    sections: list[ReportSection]
    sources_used: int
    generated_at: datetime

class ReportSection(BaseModel):
    heading: str
    risk_level: Literal["high", "medium", "low"]
    description: str
    citations: list[Citation]  # 1-5 verbatim quotes per section
    recommended_action: str

class Citation(BaseModel):
    platform: Platform
    author_pseudonym: str  # never real name
    excerpt: str  # short verbatim quote
    url: str
    upvotes: int | None
```

**Final user artifact**: The app renders `Report` through a deterministic Markdown renderer. The delivered Markdown file should include:

- Executive summary and scope note
- Evidence snapshot with source, citation, platform, and risk-count statistics
- Mermaid risk-distribution chart for Markdown viewers that support diagrams
- Risk matrix table summarizing each pitfall and recommended action
- Detailed finding sections with footnoted citations
- Open clarification questions when the query was underspecified
- Source appendix and method notes documenting the 避雷 process

The delivered artifact is also written to audit storage on every CLI/API return:
`REPORT_AUDIT_DIR` contains the exact Markdown shown to the user plus a JSON
sidecar with query, platforms, cache-hit status, audit paths, and report payload.

**Critical rule**: Every claim must be backed by a citation. The Synthesizer prompt enforces this in structured JSON; the Markdown renderer converts citations into footnotes and a source appendix.

**Model**: `claude-3-5-sonnet` (best for structured + long context).

---

### 6.5 Reflector Agent

**Responsibility**: Evaluate whether the report is "good enough" or needs another iteration.

**Heuristics it checks**:
1. **Coverage**: Did we touch all major angles the user might care about?
2. **Diversity**: Are sources spread across platforms?
3. **Specificity**: Are sections concrete or hand-wavy?
4. **Citation density**: Do claims have backing?

**Output**:
```python
class ReflectionDecision(BaseModel):
    is_sufficient: bool
    score: float  # 0-1
    gaps: list[str]  # ["missing visa application material details"]
    suggested_new_keywords: list[str]
    max_iterations_reached: bool
```

**Loop control**: Hard limit of **2 reflection iterations** to prevent runaway cost.

---

## 7. MCP Server Spec

### 7.1 Why MCP

Model Context Protocol (Anthropic, Nov 2024) is the emerging standard for LLM-tool integration. By exposing MediaCrawler as MCP, the tool becomes reusable by **any** MCP client (Claude Desktop, Cursor, Cline, Goose, etc.) — a major résumé selling point.

### 7.2 Server Implementation

- Framework: `fastmcp` (Python)
- Transport: `stdio` (default) + `sse` (for HTTP clients)
- Package name: `media-crawler-mcp`

### 7.3 Tool Catalog

| Tool name | Parameters | Returns | Notes |
|---|---|---|---|
| `search_xhs` | `keyword: str, limit: int = 20, sort: "general"\|"latest"\|"hot"` | `list[XhsPost]` | Most important platform |
| `search_zhihu` | `keyword: str, limit: int = 20, content_type: "answer"\|"article"` | `list[ZhihuItem]` | |
| `search_tieba` | `keyword: str, limit: int = 20` | `list[TiebaPost]` | |
| `search_bilibili` | `keyword: str, limit: int = 10` | `list[BiliVideo]` | Video metadata only |
| `get_post_detail` | `platform: str, post_id: str` | `PostDetail` | Full content |
| `get_comments` | `platform: str, post_id: str, limit: int = 50` | `list[Comment]` | **Highest-value tool** |
| `health_check` | — | `{"status": "ok", "platforms": {...}}` | For agents to know what's available |

### 7.4 Schemas

```python
class Post(BaseModel):
    platform: Platform
    post_id: str
    title: str
    content: str
    author_pseudonym: str
    author_id_hash: str  # SHA256 of user id, never raw
    upvotes: int | None
    comment_count: int | None
    created_at: datetime | None
    url: str
    images: list[str] = []

class Comment(BaseModel):
    platform: Platform
    comment_id: str
    parent_post_id: str
    parent_comment_id: str | None  # for nested
    content: str
    author_pseudonym: str
    upvotes: int | None
    created_at: datetime | None
```

### 7.5 Compliance Guardrails (Built into MCP layer)

- Rate limit: hard cap of **1 request per 3s per platform**
- Concurrent crawl: max 2 platforms in parallel
- No PII exposure: author IDs are SHA256-hashed before reaching the agent
- TTL on cache: 24h max, then re-fetch
- Error mode: returns empty list + log, never throws to agent

---

## 8. Agent Design (LangGraph)

### 8.1 Graph Definition

```python
from langgraph.graph import StateGraph, END

graph = StateGraph(GraphState)

graph.add_node("planner", planner_node)
graph.add_node("searcher", searcher_node)
graph.add_node("filter", filter_node)
graph.add_node("synthesizer", synthesizer_node)
graph.add_node("reflector", reflector_node)

graph.set_entry_point("planner")
graph.add_edge("planner", "searcher")
graph.add_edge("searcher", "filter")
graph.add_edge("filter", "synthesizer")
graph.add_edge("synthesizer", "reflector")

# Cyclic edge — the magic
graph.add_conditional_edges(
    "reflector",
    lambda s: "planner" if s["should_loop"] else END,
    {"planner": "planner", END: END}
)

app = graph.compile(checkpointer=MemorySaver())
```

### 8.2 GraphState

```python
class GraphState(TypedDict):
    # Input
    user_query: str
    session_id: str

    # Plan & execution
    iteration: int                        # increments each reflection loop
    current_plan: SearchPlan | None
    plan_history: list[SearchPlan]

    # Data
    raw_corpus: RawCorpus | None
    filtered_corpus: FilteredCorpus | None

    # Output
    report: Report | None
    reflection: ReflectionDecision | None
    should_loop: bool

    # Streaming
    trace_events: list[TraceEvent]        # for thinking-trace UI
```

### 8.3 Streaming Strategy

LangGraph supports native streaming via `astream_events`. We surface 4 event types to frontend:

| Event | Frontend renders as |
|---|---|
| `agent_start(name)` | "🧠 Planner is thinking..." pill |
| `tool_call(tool, args)` | "🔍 Searching XHS for '日本签证 避雷'" |
| `tool_result(count)` | "✓ Found 18 posts" |
| `token` | Streaming markdown into report area |

---

## 9. Data Schemas

All schemas are Pydantic v2 models in `backend/src/avoidpit/schemas.py`. Key invariants:

- All `datetime` fields are timezone-aware UTC
- All `url` fields validated by Pydantic `HttpUrl`
- All user-facing IDs are opaque strings (no raw platform IDs leaked)
- Use `Enum` for `Platform`: `XHS`, `ZHIHU`, `TIEBA`, `BILIBILI`, `WEIBO`

---

## 10. API Specification

### 10.1 `POST /api/chat`

**Request**:
```json
{
  "session_id": "uuid",
  "query": "我想避雷办理日本签证",
  "options": {
    "platforms": ["xhs", "zhihu"],
    "max_iterations": 2,
    "deep_mode": false
  }
}
```

**Response**: `text/event-stream`

```
data: {"type":"agent_start","payload":{"name":"planner"}}

data: {"type":"plan","payload":{"keywords":[...]}}

data: {"type":"tool_call","payload":{"tool":"search_xhs","args":{"keyword":"日本签证 避雷"}}}

data: {"type":"tool_result","payload":{"count":18}}

data: {"type":"token","payload":"## 1. 拒签红线\n\n"}

...

data: {"type":"final_report","payload":{...full Report JSON plus markdown artifact and audit paths...}}

data: [DONE]
```

### 10.2 `GET /api/health`

Returns service + MCP server + Redis + Qdrant status.

### 10.3 `POST /api/eval/run`

Trigger batch eval on a dataset. Returns job ID; results polled via `/api/eval/status/{job_id}`.

---

## 11. Frontend Spec

### 11.1 Pages

| Route | Purpose |
|---|---|
| `/` | Main chat interface |
| `/history` | Past sessions (localStorage-backed) |
| `/about` | Project info, GitHub link, disclaimer |

### 11.2 Key Components

- **ChatWindow**: Streaming chat with markdown rendering
- **ThinkingTrace**: Collapsible panel showing live agent steps
- **CitationCard**: Hover-to-preview citation with quote + source
- **ReportRenderer**: Renders the canonical Markdown artifact with evidence stats, risk matrix, source appendix, and anchor links to citations

### 11.3 UX Principles

- **Show your work**: Always display thinking trace (transparency = trust)
- **Cite or die**: Every claim has a clickable citation
- **Streaming-first**: User sees something within 1s of submitting
- **Mobile-friendly**: Single column responsive, but not a priority

---

## 12. Evaluation Framework

### 12.1 Why Eval Matters (for résumé)

Eval is the single biggest differentiator between hobby projects and production-grade systems. Plan to invest **at least 1 full week** into this.

### 12.2 Dataset Design

`backend/src/avoidpit/eval/datasets/v1.jsonl`:

```jsonl
{"id":"jp_visa_001","query":"我想避雷办理日本签证","expected_topics":["拒签红线","材料造假","领区差异","代办机构","在职证明"],"min_citations":5,"domain":"visa"}
{"id":"medical_001","query":"避雷上海医美机构","expected_topics":["资质","术后纠纷","价格陷阱"],"min_citations":3,"domain":"medical"}
...
```

Aim for **30-50 queries** across 5-8 domains (visa, medical, education, real estate, electronics, etc.).

### 12.3 Metrics

| Metric | How computed | Target |
|---|---|---|
| **Topic Coverage** | LLM judge: % expected_topics found in report | ≥ 0.75 |
| **Citation Density** | citations / section | ≥ 2.0 |
| **Citation Validity** | Sampled manual check: does quote exist in source URL? | ≥ 0.95 |
| **Avg Latency** | Wall clock end-to-end | < 60s |
| **Avg Cost** | Sum LLM costs from LangSmith | < ¥0.20 |
| **Reflection Trigger Rate** | % queries that loop | 20-40% (a healthy band) |

### 12.4 Judge Implementation

LLM-as-judge with structured rubric, using **a different model** than the one producing reports (e.g., reports = Claude, judge = GPT-4o) to avoid self-preference bias.

### 12.5 CI Integration

A nightly GitHub Action runs eval on a frozen 10-query subset and posts results to README badge.

---

## 13. Observability & Cost Control

### 13.1 Tracing Stack

- **LangSmith**: All LLM calls auto-traced via LangGraph integration
- **OpenTelemetry**: HTTP + MCP tool calls + DB queries
- **Custom event log**: SQLite table `trace_events` for offline analysis

### 13.2 Cost Dashboard

A simple `/dashboard` route (Streamlit or plain Next.js page) showing:
- Avg cost per query (last 7d)
- Token usage breakdown by agent
- LLM tier distribution
- Failure rates by platform

### 13.3 Cost-Control Levers

1. **Tier routing** (cheap models for low-stakes nodes)
2. **Prompt caching** (Anthropic prompt cache for stable parts)
3. **Comment pre-filter** (length & heuristics before LLM)
4. **Batch filtering** (20 items per LLM call)
5. **Embedding dedup** (skip near-duplicate comments)
6. **Reflection cap** (hard limit = 2)

---

## 14. Development Roadmap

### Phase 1 — MVP (Weeks 1-2)

**Goal**: end-to-end happy path on 1 platform, no fancy stuff.

- [ ] Repo scaffold + `pyproject.toml` + Docker compose skeleton
- [ ] Vendor MediaCrawler as submodule, get XHS search working locally
- [ ] Minimal LangGraph: `planner → searcher → synthesizer` (no filter, no reflector)
- [ ] CLI: `python -m avoidpit ask "我想避雷办理日本签证"` → markdown to stdout
- [ ] Basic README + architecture diagram

**Exit criterion**: 1 successful end-to-end query producing a report with ≥3 citations.

---

### Phase 2 — MCP-ification (Weeks 3-5)

**Goal**: Extract crawler layer as standalone MCP Server.

- [ ] New repo / subdir `mcp-server/` with `fastmcp` skeleton
- [ ] Implement 6 core tools (`search_xhs`, `search_zhihu`, `search_tieba`, `get_post_detail`, `get_comments`, `health_check`)
- [ ] Add rate limiting + PII hashing inside MCP layer
- [ ] Test integration with Claude Desktop — screenshot/video for README
- [ ] Backend agent now uses MCP client instead of direct calls
- [ ] Add Zhihu + Tieba platforms
- [ ] First blog post: *"用 MCP 协议封装中文 UGC 数据采集层"*

**Exit criterion**: Claude Desktop can call your MCP and successfully fetch data.

---

### Phase 3 — Multi-Agent + Quality (Weeks 6-8)

**Goal**: From "works" to "works well".

- [ ] Add Filter Agent (with batch LLM classification)
- [ ] Add Reflector Agent + cyclic edge in LangGraph
- [ ] Integrate Qdrant for comment dedup
- [ ] Build eval dataset v1 (30 queries)
- [ ] Implement LLM-as-judge runner
- [ ] Document baseline metrics in `docs/eval-methodology.md`
- [ ] Second blog post: *"用 Reflection 让你的 Agent 学会自我评估"*

**Exit criterion**: Eval scores documented; reflection loop demonstrably improves coverage on ≥3 queries.

---

### Phase 4 — Frontend + Polish (Weeks 9-10)

**Goal**: Production-feel UX.

- [ ] Next.js frontend with streaming chat
- [ ] Thinking-trace UI
- [ ] Citation hover cards
- [ ] Mobile-responsive
- [ ] Final architecture diagrams (excalidraw / mermaid)
- [ ] Demo video (5min screen recording)

**Exit criterion**: A non-developer friend can use the local app and "get it" within 1 minute.

---

### Phase 5 — Launch (Weeks 11-12)

**Goal**: Public visibility for résumé.

- [ ] GitHub README polish (badges, gifs, quickstart)
- [ ] Publish MCP Server to PulseMCP marketplace
- [ ] Third blog post (English on Medium): *"Building a Multi-Agent UGC Research System with LangGraph and MCP"*
- [ ] Post on Bilibili / Twitter / LinkedIn / Hacker News
- [ ] Update résumé + LinkedIn

**Exit criterion**: ≥50 GitHub stars OR ≥1000 blog reads OR ≥1 outside contributor / issue.

---

## 15. Compliance & Licensing

### 15.1 License Strategy

- **Your code**: Apache-2.0 (your own backend, frontend, MCP server)
- **MediaCrawler dependency**: Acknowledge in `NOTICE` file; non-commercial only
- **Project headline disclaimer** (top of README):

```
⚠️ Disclaimer:
This is a NON-COMMERCIAL educational project. It depends on MediaCrawler,
which is licensed for learning/research only. You must:
  - Run on your own machine (no public hosting for third parties)
  - Respect each platform's Terms of Service
  - Not store or redistribute crawled content
  - Use at your own legal risk
```

### 15.2 Hard Rules

- ❌ **No public hosting** for arbitrary users
- ❌ **No data sales** of any kind
- ❌ **No PII** ever leaves the MCP layer in raw form
- ✅ Rate limits enforced **at code level**, not just convention
- ✅ All cached data has 24h TTL
- ✅ README has prominent legal disclaimer

### 15.3 Mitigation: Operational Modes

| Mode | Description | Risk |
|---|---|---|
| **Local-only** | Run on your laptop, only you use it | Low |
| **Demo mode** | App ships with cached sample queries; live crawl disabled | Very low |
| **Self-host** | User runs their own copy | Low (their risk) |
| ❌ Hosted SaaS | NEVER do this | High |

When showing the project to recruiters, default to **demo mode** so they can interact with cached data immediately.

---

## 16. Resume / Portfolio Deliverables

By the end of this project, you should have:

### 16.1 GitHub Assets

- [ ] Main repo with 100+ commits over 2-3 months (consistent activity)
- [ ] Separate `media-crawler-mcp` repo (additional star magnet)
- [ ] Comprehensive README with badges, demo gif, architecture diagram
- [ ] CI status visible
- [ ] At least 1 release tag (v0.1.0)
- [ ] Issues + projects board used (shows planning ability)

### 16.2 Blog / Video Content

- [ ] 3 technical blog posts (1 Chinese on 掘金/知乎, 1 English on Medium, 1 deep-dive)
- [ ] 1 Bilibili demo video (5-8 min)
- [ ] 1 YouTube English version (optional but boosts overseas applications)

### 16.3 Distribution

- [ ] Listed on PulseMCP marketplace
- [ ] Submitted to "awesome-mcp-servers" lists
- [ ] LinkedIn project entry
- [ ] HuggingFace Space demo (cached data only)

### 16.4 Resume Bullet Points (draft now, refine later)

```
AvoidPit-Agent — Open-source AI Agent for Multi-Platform UGC Research
LangGraph · MCP · FastAPI · Next.js · Qdrant · Docker · Python · TypeScript

• Designed and implemented a 5-role Multi-Agent system (Planner/Searcher/Filter/
  Synthesizer/Reflector) using LangGraph with cyclic reflection loops, improving
  topic coverage by 40% over single-pass baselines on a 30-query eval set.

• Built a standards-compliant Model Context Protocol (MCP) server exposing Chinese
  UGC platforms (Xiaohongshu, Zhihu, Tieba) as reusable tools; deployed to PulseMCP
  marketplace and verified compatibility with Claude Desktop & Cursor.

• Engineered hybrid retrieval (BM25 + bge-zh embeddings + Cohere rerank) and
  LLM-based content classifier; reduced spam/promotional content in agent input
  by 78% while maintaining 0.91 recall on valuable comments.

• Implemented tier-routed LLM dispatching (DeepSeek for filtering, Claude for
  synthesis) and prompt caching, cutting average per-query cost by 68%.

• Full engineering stack: FastAPI async + SSE streaming, LangSmith + OpenTelemetry
  observability, Docker compose orchestration, GitHub Actions CI, 80% test coverage.

• Authored 3 technical blog posts (Chinese + English); GitHub: XX stars.
```

---

## 17. Appendix

### 17.1 Environment Variables (.env.example)

```bash
# LLM Providers
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
DEEPSEEK_API_KEY=

# LangSmith
LANGSMITH_API_KEY=
LANGSMITH_PROJECT=avoidpit-agent

# Storage
REDIS_URL=redis://localhost:6379
QDRANT_URL=http://localhost:6333
SQLITE_PATH=./data/avoidpit.db
WORKSPACE_DB_PATH=./data/greenflags-workspace.sqlite3
WORKSPACE_EVIDENCE_RETENTION=excerpt # metadata | excerpt
WORKSPACE_EVIDENCE_EXCERPT_CHARS=240

# MCP
MCP_SERVER_PATH=./mcp-server
MCP_TRANSPORT=stdio  # or 'sse'

# MediaCrawler
MEDIACRAWLER_HEADLESS=true
MEDIACRAWLER_USER_DATA_DIR=./data/playwright

# App
APP_ENV=development  # development | demo | production
APP_LOG_LEVEL=INFO
MAX_ITERATIONS=2
DEFAULT_PLATFORMS=xhs,zhihu

# Rate limiting
GLOBAL_RATE_LIMIT_RPM=20
PER_PLATFORM_DELAY_SECONDS=3
```

### 17.2 Recommended Reading / References

- LangGraph docs: https://langchain-ai.github.io/langgraph/
- MCP spec: https://modelcontextprotocol.io
- MediaCrawler: https://github.com/NanmiCoder/MediaCrawler
- FastMCP: https://github.com/jlowin/fastmcp
- Reflection pattern (Self-Refine): arxiv.org/abs/2303.17651
- Multi-agent patterns (MetaGPT): arxiv.org/abs/2308.00352

### 17.3 Open Questions to Resolve During Build

These are intentionally left for you to decide in-flight:

1. **Frontend**: Strict Next.js, or simpler Streamlit/Gradio for v1? (Recommend: Streamlit for Phase 1-3, Next.js for Phase 4)
2. **Auth**: Skip entirely? (Recommend: yes, local-only)
3. **Persistence**: How long to keep session history? (Recommend: 7 days, then auto-purge)
4. **Internationalization**: English UI from day 1, or Chinese first? (Recommend: Chinese first, English for blog/video)
5. **Eval dataset source**: Hand-curated only, or scrape from Zhihu "好问题"? (Recommend: hand-curated for v1)

### 17.4 Things You'll Want to Brag About in Interviews

When the interviewer asks "tell me about a project", here's your story arc:

1. **Problem hook**: "I noticed that for Chinese users, ChatGPT can't access the high-value 'pitfall' content on Xiaohongshu's comment sections..."
2. **Why interesting**: "It's not just a crawler — the comments are gold but also noisy, so the real challenge is the Agent layer that plans, filters, and synthesizes."
3. **Architecture decision moment**: "I initially used a single ReAct loop, but I found it couldn't handle 'is this answer complete?' so I split it into 5 specialized agents with a Reflection loop, inspired by Self-Refine."
4. **Standards play**: "To make the data layer reusable, I wrapped it as an MCP server — now any Claude/Cursor user can use my tools. This taught me a lot about emerging protocol design."
5. **Engineering rigor**: "I built a 30-query eval set and a nightly CI eval job, so I can prove the reflection loop adds 40% coverage. I also implemented tier-routed LLM dispatch to cut costs 68%."
6. **Self-aware caveat**: "Since it depends on a non-commercial crawler library, I never deployed it publicly — it's strictly for self-host / learning."

---

## End of Spec

> This spec is a **living document**. As you build, update sections — especially Section 6 (module specs) and Section 12 (eval). The act of maintaining this document is itself a résumé signal: it shows you can think and document like a staff engineer.

> Recommended next steps after reading this:
>
> 1. Clone MediaCrawler, run it locally, get one XHS query working — **today**
> 2. Set up the empty repo with the structure from Section 5 — **this week**
> 3. Write a 1-paragraph "elevator pitch" for the README — **this week**
> 4. Start Phase 1 — **next week**
