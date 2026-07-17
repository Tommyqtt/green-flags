# Phase 3 — Multi-Agent Quality Guide

> **Goal:** Turn "it produces a report" into "it produces a *good* report, and I can prove it." Un-stub the Filter and Reflector agents, add Qdrant comment dedup, and stand up an eval harness that measures topic coverage, citation density, and the effect of the reflection loop.
> **Duration:** Weeks 6–8
> **You write:** ~80% of the integration + eval code. Most agent logic already exists behind Phase 1 stubs — your job is to un-stub it, make it correct, and *measure* it.

---

## What Phase 3 Builds (and What It Skips)

| Included | Deferred to later |
| --- | --- |
| Remove Phase 1 stubs in `filter.py` + `reflector.py` | Frontend polish (Phase 4) |
| Real LLM batch Filter (heuristic + classifier + rerank) | Next.js streaming UI (Phase 4) |
| Cyclic reflection loop (`reflector → planner`) with hard cap | PulseMCP / blog launch (Phase 5) |
| Qdrant Embedder step: dedup near-duplicate comments | Cross-encoder rerank, Cohere |
| Local research workspace: sessions, topics, runs, evidence excerpts, follow-up context | Matrix/analytics dashboards |
| Eval dataset v1 (30+ queries, 5–8 domains) | Human-rated gold labels at scale |
| LLM-as-judge runner + metrics in SQLite | Real-time eval dashboards |
| Nightly CI eval on a frozen 10-query subset | Multi-model A/B harness |

**The Phase 3 graph (loop re-enabled):**

```text
planner → searcher → filter → [embedder/dedup] → synthesizer → reflector
   ▲                                                                │
   └──────────────── should_loop (gaps found, iteration < cap) ─────┘
                                                                     │
                                                                    END
```

Phase 1 ran this graph with Filter and Reflector short-circuited to passthroughs. Phase 3 makes both real and adds the dedup step the Synthesizer benefits from.

The `/api/chat` entrypoint also persists each turn to the local research workspace. Follow-up questions load prior topic evidence into Planner/Synthesizer context, and every completed run saves its plan, evidence snapshot, report payload, and assistant turn. This is not a matrix/analytics feature; it is the durable topic layer needed before deeper UI polish.

---

## Prerequisites

- Phase 2 complete: MCP boundary stable, at least XHS `search` + `get_comments` returning real data.
- Docker Qdrant running: `docker compose up -d qdrant`.
- A judge-model key set (`OPENAI_API_KEY`) — the judge must differ from the report model (avoids self-preference bias).
- You can run a full query end-to-end:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
uv run python -m greenflags ask "我想避雷办理日本签证"
```

### Conventions (read once)

| Topic | Use this | Avoid |
| --- | --- | --- |
| Un-stubbing | Delete the `# Phase 1 stub` early-`return` block; the real logic already lives below it | Rewriting the agent from scratch |
| Filter cost | Heuristic pre-filter first, then batch 20 items/LLM call (`BATCH_SIZE = 20`) | One LLM call per item |
| Reflection cap | `settings.max_iterations` (default 2) — hard stop | An unbounded `while not sufficient` |
| Judge model | `get_judge_llm()` → `settings.llm_judge_model` (`openai/gpt-4o`) | Judging with the same model that wrote the report |
| Eval truth | LLM-judge scores + a manual citation-validity spot check | Trusting a single self-reported number |
| Qdrant size | `VECTOR_SIZE = 1024` (bge-large-zh-v1.5) | Mixing embedding dims in one collection |

**Core invariant:** Quality changes must be *measured*. Every agent change in Phase 3 should move (or deliberately hold) a number on the eval set — not just "feel better."

---

## Step 1 — Establish a Baseline Before You Change Anything

You cannot claim "+40% coverage from reflection" without a before number. Run the eval harness against the **current** (stubbed) pipeline first.

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
uv run python - <<'PY'
import asyncio
from greenflags.eval.runner import run_dataset

async def main():
    results = await run_dataset("v1")
    for r in results:
        print(r.get("query_id"), r.get("topic_coverage"), r.get("citation_density"), r.get("error", ""))

asyncio.run(main())
PY
```

Record the mean `topic_coverage`, `citation_density`, and `latency_ms` somewhere durable — `docs/eval-methodology.md` has a results table. This is your **Phase 1-stub baseline**.

**Learn:** Baselines are the cheapest thing to forget and the most expensive thing to fake later. Capture it now, while the stubs are still in place.

**Exit check:** You have a committed baseline row: `{stage: "phase1-passthrough", coverage: X, density: Y, latency: Z}`.

---

## Step 2 — Un-stub the Filter Agent

Open `backend/src/greenflags/agents/filter.py`. The real implementation is already written — it sits **below** an early `return` block marked:

```python
    # ── Phase 1 stub: passthrough — copy raw_corpus to filtered_corpus ────────
    ...
    return {**state, "filtered_corpus": passthrough}
    # ── End Phase 1 stub — restore logic below in Phase 3 ─────────────────────
```

### 2a — Remove the stub

Delete the stub block (everything from the `# Phase 1 stub` comment through the `return` and its closing `# End Phase 1 stub` marker). Execution now falls through to the real path:

1. `_ensure_plan_signals()` — backfills `pitfall_signals` / `topic_entities` if the planner omitted them.
2. Heuristic gate per item — `_heuristic_filter()` (length, link density, emoji ratio) + `passes_heuristic_intent()` (intent overlap). Auto-rejects never reach the LLM.
3. Batch LLM classification — `_classify_batch()` labels each item `valuable | promotional | spam | off_topic | low_quality`.
4. Lexical rerank of survivors — `rank_posts(top_k=40)`, `rank_comments(top_k=100)`.

### 2b — Verify the cost shape

The whole point of batching is amortized cost. Confirm the filter makes `ceil(n_items / 20)` LLM calls, not `n_items`:

```bash
cd ~/Desktop/green-flags   # adjust to your clone path
uv run python -m greenflags ask "我想避雷办理日本签证" 2>&1 | rg "filter_node_done|filter_batch_failed"
```

You want one `filter_node_done` line with a `ratio` like `42%` — not a wall of per-item calls.

**Learn:** A heuristic pre-filter that runs for free in front of an LLM classifier is the highest-leverage cost lever in the system. The model never sees items a regex already disqualified.

**Exit check:** `filter_node_done` logs a `retained_ratio` well below 1.0, and re-running Step 1's eval shows coverage **held or improved** while citation noise drops. If coverage *collapses*, your intent gate (`passes_heuristic_intent`) is too aggressive — loosen `min_score`.

---

## Step 3 — Un-stub the Reflector and Close the Loop

Open `backend/src/greenflags/agents/reflector.py`. Same pattern: a Phase 1 stub returns `is_sufficient=True` unconditionally before the real logic.

### 3a — Remove the stub

Delete the block between `# ── Phase 1 stub: always end` and `# ── End Phase 1 stub`. The real path:

1. Hard stop if `iteration >= settings.max_iterations` → `max_iterations_reached=True`, `should_loop=False`. **Never** remove this guard.
2. Summarizes the report (headings, risk levels, citation counts).
3. Asks `llm_reflector_model` for a JSON verdict (`is_sufficient`, `score`, `gaps`, `suggested_new_keywords`).
4. `should_loop = not is_sufficient`.

### 3b — Feed reflection back into the Planner

The cyclic edge already exists in `graph.py` (`_route_after_reflector` → `"planner"` when `should_loop`). But a loop is pointless if the second planner pass ignores the gaps. Confirm the Planner consumes `reflection.gaps` / `suggested_new_keywords`:

```bash
rg "reflection|gaps|suggested_new_keywords|plan_history" backend/src/greenflags/agents/planner.py
```

If the Planner does not read prior reflection feedback, wire it: on `iteration > 0`, inject `state["reflection"].gaps` into the planner prompt so the new plan targets the missing angles (this is the `reflection_feedback` field from the spec's `PlannerInput`).

### 3c — Add the JSON-fence guard

The reflector parses `json.loads(raw)` directly. DeepSeek occasionally wraps JSON in markdown fences. Reuse the `_strip_json_fences()` helper pattern from `filter.py` before `json.loads` to avoid a `JSONDecodeError` killing the loop.

**Learn:** The reflection loop is the headline résumé feature ("Self-Refine-inspired"). Its value is only real if (a) it sometimes triggers and (b) the re-plan actually targets the gap. A loop that re-runs the *same* plan is theater.

**Exit check:** On at least one eval query you can see in logs: `reflector_node_done is_sufficient=False` → a second `planner` pass with different keywords → higher final coverage. The loop must **never** exceed `max_iterations`.

---

## Step 4 — Add the Qdrant Embedder / Dedup Step

Comment sections are gold but repetitive — the same warning gets reposted dozens of times. Dedup near-duplicates before synthesis so the Synthesizer sees *distinct* signal, not volume.

**Files:**

```text
backend/src/greenflags/storage/qdrant_client.py   # ensure_collection, upsert_comments (exist)
backend/src/greenflags/agents/embedder.py          # NEW — the dedup node
backend/src/greenflags/agents/graph.py             # insert node between filter and synthesizer
```

### 4a — Confirm the Qdrant scaffolding

`qdrant_client.py` already has `ensure_collection()` and `upsert_comments()` (collection `greenflags_comments`, `VECTOR_SIZE = 1024`, cosine). The `upsert_comments` docstring even says *"TODO (Phase 3): call this from the Embedder step."* That Embedder step is what you build now.

### 4b — Build the embedder node

```python
async def embedder_node(state: GraphState) -> GraphState:
    corpus = state["filtered_corpus"]
    if corpus is None or not corpus.comments:
        return state
    await ensure_collection()
    vectors = await embed_texts([c.content for c in corpus.comments])  # bge-large-zh-v1.5
    kept = _greedy_dedup(corpus.comments, vectors, threshold=0.92)      # cosine ≥ 0.92 → duplicate
    deduped = corpus.model_copy(update={"comments": kept})
    return {**state, "filtered_corpus": deduped}
```

Rules:

- Embed with `bge-large-zh-v1.5` (local) — it is Chinese-native and the 1024-dim default already matches `VECTOR_SIZE`.
- Greedy dedup: keep a comment only if its max cosine similarity to already-kept comments is `< threshold` (start at `0.92`).
- Prefer the higher-`upvotes` member of a duplicate cluster.
- Dedup is **best-effort**: if embedding fails, log and pass the corpus through unchanged. Never let dedup drop the whole corpus.

### 4c — Insert into the graph

```python
graph.add_node("embedder", embedder_node)
graph.add_edge("filter", "embedder")
graph.add_edge("embedder", "synthesizer")
# remove the old filter → synthesizer edge
```

**Learn:** Semantic dedup is the difference between "we found 200 comments" and "we found 30 *distinct* experiences." For synthesis quality, distinctness beats raw count — and it cuts synthesizer token cost.

**Exit check:** On a high-volume query, `embedder_node` logs `kept < input` (e.g. 120 → 34), and the report's citations are visibly less repetitive. Coverage on the eval set holds.

---

## Step 5 — Grow the Eval Dataset to 30+ Queries

`backend/src/greenflags/eval/datasets/v1.jsonl` ships with 5 rows. Expand to **30–50** across 5–8 domains (visa, medical, rental, education, electronics, beauty, travel, finance…).

Row schema (already used by `runner.py` + `judges.py`):

```jsonl
{"id":"travel_001","query":"避雷云南旅游团","expected_topics":["低价团","强制购物","导游套路","行程缩水","自费项目"],"min_citations":3,"domain":"travel"}
```

Guidelines:

- `expected_topics` are the angles a *good* report must touch — the judge measures coverage against these.
- 4–6 topics per query; concrete, colloquial Chinese ("强制购物", not "consumer rights").
- Prefer specific, curated prompts over generic ones: include a city, role, company/service type, product category, or life situation when it helps retrieval (e.g. "深圳产品经理面试外包岗怎么避雷", not just "找工作怎么避雷").
- Hand-curate for v1 (the spec's recommendation). Do not auto-scrape — you want clean ground truth.
- Keep a frozen 10-query subset (`v1_ci.jsonl`) for CI so nightly runs are cheap and stable.

**Exit check:** `uv run python -c "from greenflags.eval.runner import load_dataset; print(len(load_dataset('v1')))"` prints ≥ 30.

---

## Step 6 — Run the Judge and Document Metrics

The harness is built: `runner.py` runs each query through the graph, `judges.py` scores with `get_judge_llm()` (GPT-4o), results carry `topic_coverage`, `specificity`, `total_citations`, `citation_density`.

### 6a — Full eval run

```bash
uv run python - <<'PY'
import asyncio, statistics
from greenflags.eval.runner import run_dataset

async def main():
    rows = await run_dataset("v1")
    ok = [r for r in rows if "error" not in r]
    print("n", len(ok), "/", len(rows))
    print("coverage", round(statistics.mean(r["topic_coverage"] for r in ok), 3))
    print("density ", round(statistics.mean(r["citation_density"] for r in ok), 3))
    print("latency ", round(statistics.mean(r["latency_ms"] for r in ok)))

asyncio.run(main())
PY
```

### 6b — Manual citation-validity check

The judge cannot verify a quote actually exists at its URL. Sample 10 citations by hand, open the URLs, confirm the `excerpt` is really there. Record the validity rate (target ≥ 0.95). This is the metric recruiters trust most because it is un-game-able.

### 6c — Write up the baseline table

Fill `docs/eval-methodology.md` with a table comparing **phase1-passthrough** (Step 1) vs **phase3-full** (now):

| Stage | Topic Coverage | Citation Density | Reflection Trigger Rate | Avg Latency |
| --- | --- | --- | --- | --- |
| phase1-passthrough | … | … | 0% (stubbed) | … |
| phase3-full | … | … | …% | … |

**Targets (from the spec):** coverage ≥ 0.75, density ≥ 2.0, citation validity ≥ 0.95, latency < 60s, reflection trigger rate 20–40%.

**Learn:** The single biggest separator between a hobby project and a "production-grade" one is a *measured* before/after. "Reflection improved coverage by 40%" is a résumé bullet only if you have both numbers.

**Exit check:** `docs/eval-methodology.md` has a populated comparison table, and you can state the reflection loop's measured coverage delta on ≥ 3 queries.

Status note from 2026-06-13: the full `v1` run was attempted and documented in
`docs/eval-methodology.md`, but halted after 7/30 rows because repeated XHS
`DataFetchError` / 0-row searches made hard reflected queries take about
8 minutes. The measured reflection delta exists for ≥ 3 queries, but a clean
30-query `phase3-full` benchmark should wait for XHS recovery or an eval-time
platform circuit breaker.

---

## Step 7 — Nightly CI Eval

Add a GitHub Action that runs the frozen 10-query subset nightly and surfaces the result.

**File:** `.github/workflows/eval.yml`

```yaml
name: nightly-eval
on:
  schedule: [{ cron: "0 18 * * *" }]   # 02:00 CST
  workflow_dispatch:
jobs:
  eval:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { submodules: recursive }
      - uses: astral-sh/setup-uv@v3
      - run: uv sync
      - name: Run frozen eval subset
        env:
          DEEPSEEK_API_KEY: ${{ secrets.DEEPSEEK_API_KEY }}
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
        run: uv run python -m greenflags eval --dataset v1_ci --out eval-results.json
      - uses: actions/upload-artifact@v4
        with: { name: eval-results, path: eval-results.json }
```

**Scope guard:** Live crawling in CI is flaky and may need a logged-in session. Two acceptable options: (a) run the judge against **cached** corpus fixtures so CI never crawls, or (b) mark the live path as manual and only eval the synthesis/judge stages in CI. Document whichever you choose — do not let a flaky crawl turn the badge red on unrelated PRs.

**Exit check:** `workflow_dispatch` produces an `eval-results.json` artifact; the run is green and reproducible.

---

## Step 8 — Tests and Quality Gates

```bash
uv run pytest backend/tests -q
uv run pytest mcp-server/tests -q
uv run ruff check .
```

**Unit test targets for Phase 3:**

- Filter: heuristic gate rejects short/link-spam/emoji-heavy items; batch classifier parses fenced + unfenced JSON; classifier error falls back to `valuable` (fail-open, not fail-closed).
- Reflector: hard stop fires exactly at `max_iterations`; `should_loop` follows `is_sufficient`; fenced JSON is tolerated.
- Embedder: dedup keeps the higher-upvote member; embedding failure passes corpus through unchanged.
- Eval: `load_dataset` filters by `query_ids`; `score_report(None)` returns the zeroed scaffold, not a crash.

---

## Debugging Playbook

### Reflection loops forever / never stops

The `iteration >= max_iterations` guard is gone or unreachable. It must be the **first** check in `reflector_node`, before any LLM call. Verify `iteration` actually increments on every return path.

### Reflection never triggers

`is_sufficient` is always true. Either the judge prompt's `score >= 0.75` threshold is too lax for your reports, or the reflector model rubber-stamps. Lower the bar temporarily and confirm the loop *can* fire, then tune.

### Filter nukes everything (`retained_ratio` ≈ 0)

The intent gate is too strict. `passes_heuristic_intent(min_score=...)` is rejecting on-topic items. Loosen `min_score`, or check that `_ensure_plan_signals` is producing real `pitfall_signals` from the plan.

### Qdrant dedup drops the whole corpus

Threshold too low, or every vector is identical (embedding returned zeros). Log `max_similarity` distribution; a healthy run shows a spread, not all-1.0. Start conservative at `0.92` and lower only if duplicates survive.

### Judge scores are wildly inconsistent run-to-run

You are judging with the report model (self-preference) or the judge sees no `expected_topics`. Confirm `get_judge_llm()` resolves to `llm_judge_model` (a *different* provider) and that dataset rows carry `expected_topics`.

---

## Phase 3 Exit Criteria

You are done when all are true:

- `filter.py` and `reflector.py` Phase 1 stubs are removed; the real logic runs.
- The reflection loop demonstrably re-plans on gaps and **never** exceeds `max_iterations`.
- A Qdrant Embedder node deduplicates comments between Filter and Synthesizer.
- The eval dataset has ≥ 30 queries across ≥ 5 domains.
- `docs/eval-methodology.md` has a baseline-vs-Phase-3 metrics table with real numbers.
- Reflection improves topic coverage on ≥ 3 queries (measured, not asserted).
- Nightly CI eval produces an artifact and stays green.
- `uv run pytest -q` passes.

---

## Portfolio Deliverables

- `docs/eval-methodology.md` — methodology + the before/after metrics table (the centerpiece).
- A short engineering note / blog post:

```text
用 Reflection 让你的 Agent 学会自我评估：我如何用 30 条评测集证明它真的变好了
```

Suggested outline:

1. Why "it looks good" is not evidence — the case for an eval set.
2. Designing `expected_topics` as ground truth for Chinese pitfall research.
3. LLM-as-judge: why the judge must be a different model.
4. The reflection loop: when it helps, when it just burns tokens, and the hard cap.
5. Semantic dedup: distinct experiences beat comment volume.

---

## What Comes Next

Phase 4 is the product surface:

- Replace the Phase 1–3 Streamlit app with a Next.js streaming chat UI.
- Render the thinking-trace (`agent_start` / `tool_result` / `reflection` events) live.
- Citation hover cards and an anchored report renderer.
- A 5-minute demo video.

Do not start Phase 4 until the eval numbers are stable. A pretty UI on top of an unmeasured agent is a worse résumé story than an ugly CLI with a real eval table.
