# Green Flags Working Log

This log is a learning diary for the project. It records not only what changed,
but why each engineering choice mattered.

## Project Frame

Green Flags is a multi-agent Chinese UGC pitfall researcher. The core question is:

> Given a vague "我想避雷..." query, can the system collect real evidence,
> separate noise from useful experience, and produce a cited, specific report?

The durable engineering theme is evidence discipline. Every phase tries to move
from "the model sounds plausible" toward "the system can show what it used and
why the result improved."

## Phase 0: Environment And Monorepo

Primary guide: `docs/phase-0-environment.md`.

What was established:

- Single monorepo: `backend`, `mcp-server`, `frontend`, `third_party/MediaCrawler`.
- Python 3.11+ and `uv` as the project runtime.
- Redis and Qdrant via Docker Compose.
- LiteLLM-based model routing for DeepSeek, Anthropic, Qwen, and OpenAI.

Engineering lesson:

The environment is part of the product. A multi-agent project has many moving
parts, so reproducible setup is not admin work; it is how future debugging stays
possible.

Exit criteria:

- `uv run python -m greenflags ...` works from the repo.
- Local services can start with Docker Compose.
- Model keys and crawler credentials are isolated in `.env`.

## Phase 1: MVP Pipeline

Primary guide: `docs/phase-1-mvp.md`.

Initial graph:

```text
planner → searcher → filter → synthesizer → reflector
```

Phase 1 behavior:

- Planner translated a user query into platform-specific keyword groups.
- Searcher called MCP tools backed by MediaCrawler.
- Filter and Reflector were initially lightweight/stubbed.
- Synthesizer produced a structured cited report.

Engineering lesson:

The first useful system should be thin but end to end. The project became easier
to reason about once a real query could move from CLI input to crawled evidence
to report output.

Important design choice:

MediaCrawler search for Xiaohongshu uses keyword search. It is not a homepage
feed scanner. That means relevance begins with planner keywords, not with local
post-filter magic.

## Phase 2: MCP And MediaCrawler Boundary

Primary guide: `docs/phase-2-engineering.md`.

What matured:

- MCP server became the boundary between backend agents and crawler mechanics.
- Backend `searcher` used typed `Post` / `Comment` models instead of raw dicts.
- Platform availability and crawler failures became explicit behavior.

Engineering lesson:

The MCP adapter is a contract boundary. The backend should not need to know how
browser sessions, cookies, or platform-specific details work. It should ask for
search results and receive normalized evidence.

Common pitfall:

Do not overfit the backend to one platform's raw shape. Normalize early at the
MCP boundary, then keep backend agents schema-driven.

## Phase 3: Quality, Filtering, Reflection, Evaluation

Primary guide: `docs/phase-3-quality.md`.

What changed:

- Filter became a real quality gate instead of a pass-through.
- Embedder/dedup reduced repetitive evidence.
- Reflector could identify gaps and loop back to the planner.
- Eval methodology and cached fixtures made quality changes measurable.

Engineering lesson:

Quality claims need numbers. The most important mindset shift was from "the
answer looks better" to "coverage, specificity, citation density, and reflection
behavior can be compared."

Current eval pattern:

- Live eval measures the whole graph but depends on crawler/session health.
- Cached eval isolates filter/embed/synthesis/judge behavior.
- CI should prefer cached fixtures so unrelated PRs are not broken by crawler
  login state.

## Report Artifact Work

Related files:

- `backend/src/greenflags/reporting/markdown.py`
- `backend/tests/unit/test_markdown_report.py`

What changed:

- Reports can be rendered to canonical Markdown.
- The Markdown artifact includes evidence snapshot, risk matrix, findings,
  source appendix, method notes, and optional audit files.

Engineering lesson:

Structured JSON is good for machines, but a project also needs human-readable
artifacts. Markdown reports make results inspectable and shareable without
opening the app.

## Clarifier Agent

Related files:

- `backend/src/greenflags/agents/clarifier.py`
- `backend/src/greenflags/agents/graph.py`
- `backend/src/greenflags/__main__.py`

Why it was added:

Many broad "避雷" questions are vague because the risk profile depends on user
context. For example, Japanese visa advice changes by visa type, age, occupation,
financial proof, travel history, prior rejections, and whether the user has US or
Schengen visas.

What changed:

- Graph entry became `clarifier → planner → ...`.
- Clarifier emits missing dimensions and questions.
- Planner uses clarification context to broaden search angles.
- Synthesizer includes scope notes and remaining open questions.
- CLI gained:

```bash
uv run python -m greenflags clarify "我想避雷日本签证办理中常见踩坑点"
uv run python -m greenflags ask "我想避雷日本签证办理中常见踩坑点" --clarify
```

Engineering lesson:

Clarification does not have to block the whole pipeline. A non-blocking clarifier
can improve search and make assumptions visible. The interactive CLI path then
lets a human test the full loop when desired.

## WebRAG Evidence Lane

Related doc: `docs/webrag-evidence.md`.

Why it was considered:

UGC is excellent for lived experiences, but not every pitfall is best discovered
from social platforms. Visa, rental, medical, legal, finance, and contract topics
often require official or general web context.

Design decision:

Web pages should not be forced into `Post` / `Comment`.

New evidence types:

- `WebDocument`
- `WebCorpus`
- `WebCitation`
- `WebSourceType`

Report sections now have:

- `citations`: UGC evidence.
- `web_citations`: web evidence.

Engineering lesson:

Evidence type separation prevents category errors. A user's complaint is not
policy. An agency blog is not lived experience. An official page is not proof
that every user experience follows the rule perfectly.

## WebRAG Evidence And Answer Experiments

Evidence-pool command:

```bash
uv run python -m greenflags eval-webrag-evidence \
  --dataset web_impact_v1 \
  --out data/eval/webrag-evidence-results.json
```

Deterministic answer command:

```bash
uv run python -m greenflags eval-webrag-answer \
  --dataset web_impact_v1 \
  --out data/eval/webrag-answer-results.json
```

Evidence-pool result on 2026-06-19:

| Metric | Value |
|---|---:|
| Query count | 3 |
| Mean UGC-only evidence coverage | 0.40 |
| Mean UGC + web evidence coverage | 1.00 |
| Mean coverage delta | +0.60 |
| Queries improved | 3 / 3 |

Deterministic answer result on 2026-06-19:

| Metric | Value |
|---|---:|
| Query count | 3 |
| Mean UGC-only answer coverage | 0.40 |
| Mean UGC + web answer coverage | 1.00 |
| Mean answer coverage delta | +0.60 |
| Queries improved | 3 / 3 |

Interpretation:

This proves a narrow but useful claim: for fixture queries designed around
official/process gaps, web evidence increases both:

- the set of expected topics the evidence pool can support
- the expected topics covered by a deterministic cited answer artifact

It does not yet prove live LLM report quality, because the answer check is
extractive and fixture-based.

Next learning step:

Build a live `web_researcher_node`, then run an A/B report-quality eval:

- UGC-only LLM-generated report
- UGC + WebRAG LLM-generated report

Only then claim final answer improvement.

## Current Mental Model

The system now has three different "specificity" levers:

1. Clarifier: asks what user context is missing.
2. Planner/Searcher: retrieves better UGC evidence.
3. WebRAG: supplies official/process baseline evidence.

The strongest version of the project will use all three while preserving source
boundaries in the final report.

## Commands Worth Remembering

Clarifier only:

```bash
uv run python -m greenflags clarify "我想避雷日本签证办理中常见踩坑点"
```

Interactive clarified run:

```bash
uv run python -m greenflags ask "我想避雷日本签证办理中常见踩坑点" --clarify
```

Cached eval:

```bash
uv run python -m greenflags eval \
  --dataset v1_ci \
  --cached-fixtures v1_ci \
  --out eval-results.json
```

WebRAG evidence coverage:

```bash
uv run python -m greenflags eval-webrag-evidence \
  --dataset web_impact_v1 \
  --out data/eval/webrag-evidence-results.json
```

WebRAG deterministic answer coverage:

```bash
uv run python -m greenflags eval-webrag-answer \
  --dataset web_impact_v1 \
  --out data/eval/webrag-answer-results.json
```

Unit verification:

```bash
uv run pytest backend/tests/unit
uv run ruff check backend/src/greenflags backend/tests/unit
```
