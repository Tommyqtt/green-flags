# Evaluation Methodology

> Eval is what separates hobby projects from production-grade systems.

## Dataset

**Location**: `backend/src/greenflags/eval/datasets/v1.jsonl`

**Format**:
```jsonl
{"id":"jp_visa_001","query":"我想避雷办理日本签证","expected_topics":["拒签红线","材料造假","领区差异","代办机构","在职证明"],"min_citations":5,"domain":"visa"}
```

**Current size**: 30 queries in `v1`; 10 frozen queries in `v1_ci`.

**Target**: 30–50 queries across 5–8+ domains (visa, medical, rental, education, electronics, etc.)

**Cultivation rule**: prefer specific, curated query contexts over generic
consumer-advice prompts. A strong eval query names at least one concrete scope:
city (`深圳`, `北京`, `上海`), role (`产品经理`, `算法工程师`), company/service type
(`外包岗`, `月子中心`, `留学中介`), product category (`索尼微单`, `隐形牙套`),
or user situation (`给失能老人选养老院`). This keeps the benchmark aligned with
the product goal: retrieve local, role-specific, lived pitfall evidence rather
than broad evergreen tips.

## Metrics

| Metric | Definition | Target |
|---|---|---|
| **Topic Coverage** | % of `expected_topics` found in report (LLM judge) | ≥ 0.75 |
| **Citation Density** | total citations / sections | ≥ 2.0 |
| **Citation Validity** | sampled manual check: does quote exist at URL? | ≥ 0.95 |
| **Avg Latency** | wall clock end-to-end | < 60s |
| **Avg Cost** | sum LLM costs from LangSmith | < ¥0.20 |
| **Reflection Trigger Rate** | % queries that loop | 20–40% (healthy band) |

## Judge Design

- **Model**: GPT-4o (different from production model to avoid self-preference bias)
- **Location**: `backend/src/greenflags/eval/judges.py`
- **Rubric**: Topic coverage + specificity score, both 0–1

## Running Eval

```bash
# CLI: single query
uv run python -m greenflags ask "我想避雷办理日本签证"

# API: batch eval job
curl -X POST http://localhost:8000/api/eval/run \
  -H "Content-Type: application/json" \
  -d '{"dataset": "v1", "query_ids": []}'

# Poll result
curl http://localhost:8000/api/eval/status/{job_id}
```

## CI Integration (Phase 3+)

A nightly GitHub Action runs eval on the frozen 10-query subset and uploads an
`eval-results.json` artifact.

Chosen scope guard: **option A, cached corpus fixtures**. CI loads
`backend/src/greenflags/eval/fixtures/v1_ci.jsonl` and runs:

```bash
uv run python -m greenflags eval \
  --dataset v1_ci \
  --cached-fixtures v1_ci \
  --out eval-results.json
```

This intentionally skips Planner, Searcher, MCP, MediaCrawler, and live browser
login state. The CI job still exercises the downstream quality path
(Filter → Embedder no-op for post-only fixtures → Synthesizer → Judge), so it can
catch report-generation and scoring regressions without turning red because XHS
or Zhihu crawling is unavailable.

Local verification on 2026-06-13 wrote
`data/eval/nightly-cached-v1-ci-results.json`:

| Stage | Rows | Topic Coverage | Citation Density | Reflection Trigger Rate | Avg Latency |
|---|---:|---:|---:|---:|---:|
| `phase3-cached-ci` | 10/10 | 0.66 | 1.23 | 0% | 8.5s |

```yaml
# .github/workflows/eval.yml
on:
  schedule:
    - cron: '0 18 * * *'  # 02:00 China Standard Time
  workflow_dispatch:
```

## WebRAG Evidence-Pool Check

This check is narrower than the LLM-as-judge report eval. It asks whether cached
web evidence increases the expected-topic coverage available to the evidence
pool before synthesis, and whether a deterministic cited answer built from that
evidence covers more expected topics.

Command:

```bash
uv run python -m greenflags eval-webrag-evidence \
  --dataset web_impact_v1 \
  --out data/eval/webrag-evidence-results.json

uv run python -m greenflags eval-webrag-answer \
  --dataset web_impact_v1 \
  --out data/eval/webrag-answer-results.json
```

Local verification on 2026-06-19:

| Dataset | Rows | UGC Coverage | UGC + Web Coverage | Delta | Improved Queries |
|---|---:|---:|---:|---:|---:|
| `web_impact_v1` | 3 | 0.40 | 1.00 | +0.60 | 3/3 |

Deterministic answer artifact check:

| Dataset | Rows | UGC Answer Coverage | UGC + Web Answer Coverage | Delta | Improved Queries |
|---|---:|---:|---:|---:|---:|
| `web_impact_v1` | 3 | 0.40 | 1.00 | +0.60 | 3/3 |

Interpretation: this is evidence that WebRAG can improve both **evidence
coverage** and deterministic **answer coverage** for topics where
official/process information matters. It is not yet a live LLM A/B benchmark.
See `docs/webrag-evidence.md`.

## Baseline (Phase 1, no filter/reflector)

Baseline run: `phase1-passthrough` on dataset `v1` (10 queries), generated
2026-06-05. The Filter and Reflector were still Phase 1 passthrough stubs.

Run config:

- Judge model: `dashscope/qwen-plus` (Qwen via LiteLLM; used because local `OPENAI_API_KEY` is not set)
- `MEDIACRAWLER_MAX_KEYWORDS_PER_RUN=1`
- `MEDIACRAWLER_MAX_POSTS_PER_KEYWORD=5`
- `MEDIACRAWLER_COMMENTS_DURING_SEARCH=false`
- `MEDIACRAWLER_FETCH_COMMENTS_TOP_N=0`

Artifact: `data/eval/phase1-passthrough-v1-baseline.json`

| Metric | Baseline | Target (Phase 3) |
|---|---|---|
| Topic Coverage | 0.46 | ≥ 0.75 |
| Citation Density | 1.55 | ≥ 2.0 |
| Avg Latency | 53.3s | < 60s |
| Avg Cost | TBD | < ¥0.20 |

Per-query scores:

| Query ID | Topic Coverage | Citation Density | Latency |
|---|---:|---:|---:|
| `jp_visa_001` | 0.40 | 1.50 | 68.9s |
| `medical_001` | 0.60 | 1.75 | 58.7s |
| `rental_001` | 0.60 | 1.00 | 67.7s |
| `edu_001` | 0.60 | 2.67 | 65.4s |
| `electronics_001` | 0.40 | 2.00 | 62.4s |
| `renovation_001` | 0.40 | 2.00 | 45.4s |
| `travel_001` | 0.00 | 1.25 | 45.0s |
| `car_001` | 0.40 | 1.00 | 37.7s |
| `pet_001` | 0.60 | 1.33 | 42.8s |
| `wedding_001` | 0.60 | 1.00 | 38.8s |

## Phase 3 Step 2 (real filter, reflector still stubbed)

Run: `phase3-filter` on dataset `v1` (10 queries), generated 2026-06-05.
The Filter runs the real heuristic + batch LLM path; the Reflector is still the
Phase 1 passthrough.

Run config:

- Judge model: `dashscope/qwen-plus`
- `MEDIACRAWLER_MAX_KEYWORDS_PER_RUN=1`
- `MEDIACRAWLER_MAX_POSTS_PER_KEYWORD=5`
- `MEDIACRAWLER_COMMENTS_DURING_SEARCH=false`
- `MEDIACRAWLER_FETCH_COMMENTS_TOP_N=0`

Artifact: `data/eval/phase3-filter-v1-results.json`

Important caveat: during this run, XHS search returned `RetryError` / 0 posts
for every query, while Zhihu returned 5 posts. The result mainly measures
filter robustness on a small Zhihu-only corpus, not final multi-platform quality.

| Metric | Phase 1 Baseline | Phase 3 Step 2 | Delta |
|---|---:|---:|---:|
| Topic Coverage | 0.46 | 0.48 | +0.02 |
| Citation Density | 1.55 | 1.48 | -0.07 |
| Avg Latency | 53.3s | 49.5s | -3.8s |

Per-query scores:

| Query ID | Topic Coverage | Citation Density | Latency |
|---|---:|---:|---:|
| `jp_visa_001` | 0.40 | 1.33 | 48.6s |
| `medical_001` | 0.60 | 2.33 | 50.7s |
| `rental_001` | 0.80 | 1.75 | 50.5s |
| `edu_001` | 0.20 | 1.67 | 46.6s |
| `electronics_001` | 0.20 | 1.33 | 46.7s |
| `renovation_001` | 0.60 | 1.25 | 48.0s |
| `travel_001` | 0.00 | 1.00 | 46.3s |
| `car_001` | 0.60 | 1.20 | 53.6s |
| `pet_001` | 0.60 | 1.50 | 46.9s |
| `wedding_001` | 0.80 | 1.40 | 57.1s |

Step 2 exit check: coverage held slightly above baseline, and the filter logs
showed retained ratios below 1.0 (usually `80%` on 5-post smoke corpora). Citation
density did not improve yet, so Step 3 reflection should target missing angles
instead of treating the filter as the full quality fix.

## Phase 3 Step 3 Smoke (reflector loop enabled)

Run: single-query smoke on `travel_001`, generated 2026-06-06, with
`MAX_ITERATIONS=1`. The Reflector was enabled and the graph looped once:

- First pass keyword: `带爸妈旅游团踩坑`
- Reflector: `is_sufficient=False`, `score=0.65`, `should_loop=True`
- Second pass keyword: `旅行社资质查询`
- Hard stop: `reflector_max_iterations_reached iteration=1`

Measured result:

| Query ID | Step 2 Coverage | Step 3 Coverage | Step 3 Citation Density | Latency |
|---|---:|---:|---:|---:|
| `travel_001` | 0.00 | 0.60 | 2.00 | 99.6s |

The improved topics were `低价团套路`, `强制购物`, and `自费项目`. Remaining
gaps were `导游态度` and `行程缩水`. This is a smoke result, not a full-dataset
Step 3 aggregate; the next full eval should run after deciding whether to keep
`MAX_ITERATIONS=1` for cost or use the default `2` for quality experiments.

## Phase 3 Step 4 Smoke (embedder dedup inserted)

Run: synthetic repeated-comment smoke, generated 2026-06-06. The graph compiled
with the new `filter → embedder → synthesizer` edge, and `embedder_node` reduced
4 repeated comments to 2 distinct comments:

- Before: 4 comments
- After: 2 comments
- Kept IDs: `c2`, `c3`

This verifies the semantic dedup behavior and graph insertion without depending
on live crawler comments. A real high-volume comment eval is still pending because
the current smoke config has `MEDIACRAWLER_COMMENTS_DURING_SEARCH=false` and
`MEDIACRAWLER_FETCH_COMMENTS_TOP_N=0`, while XHS search is still returning
`RetryError` / 0 posts in recent runs.

## Phase 3 Step 6 CI Eval (filter + embedder + reflector)

Run: `phase3-full-ci` on frozen dataset `v1_ci` (10 queries), generated
2026-06-07. The graph included real Filter, Embedder, Synthesizer, and Reflector
with one allowed reflection loop (`MAX_ITERATIONS=1`).

Run config:

- Judge model: `dashscope/qwen-plus`
- `MAX_ITERATIONS=1`
- `MEDIACRAWLER_MAX_KEYWORDS_PER_RUN=1`
- `MEDIACRAWLER_MAX_POSTS_PER_KEYWORD=5`
- `MEDIACRAWLER_COMMENTS_DURING_SEARCH=false`
- `MEDIACRAWLER_FETCH_COMMENTS_TOP_N=0`

Artifact: `data/eval/phase3-full-v1-ci-results.json`

Important caveats:

- XHS was intermittently available: some rows returned XHS posts; many second
  passes failed with `DataFetchError` and fell back to Zhihu-only evidence.
- Comments were disabled, so the Embedder node was present in the graph but did
  not affect this run's corpus.
- Reflection triggered frequently, but the second-pass keywords sometimes drifted
  away from the judge's missing topics (for example, `二手车交易平台对比` did not
  recover accident/flood/odometer evidence).

Comparison on the frozen 10-query subset:

| Stage | Topic Coverage | Citation Density | Reflection Trigger Rate | Avg Latency |
|---|---:|---:|---:|---:|
| `phase1-passthrough` | 0.46 | 1.55 | 0% | 53.3s |
| `phase3-filter` | 0.48 | 1.48 | 0% | 49.5s |
| `phase3-full-ci` | 0.34 | 1.66 | 70% | 89.2s |

Per-query scores:

| Query ID | Topic Coverage | Citation Density | Reflection Triggered | Latency |
|---|---:|---:|---:|---:|
| `jp_visa_001` | 0.20 | 1.00 | yes | 106.6s |
| `medical_001` | 0.60 | 1.75 | yes | 105.2s |
| `rental_001` | 0.20 | 2.00 | no | 53.1s |
| `edu_001` | 0.60 | 1.00 | yes | 100.3s |
| `electronics_001` | 0.60 | 2.00 | yes | 97.0s |
| `renovation_001` | 0.20 | 1.75 | no | 51.9s |
| `travel_001` | 0.20 | 1.75 | no | 57.5s |
| `car_001` | 0.00 | 1.33 | yes | 105.0s |
| `pet_001` | 0.60 | 2.00 | yes | 102.9s |
| `wedding_001` | 0.20 | 2.00 | yes | 111.9s |

Step 6 conclusion: the eval harness and reflection metrics now work, but the
current Reflector is not calibrated enough to call this an improvement. Trigger
rate is above the healthy 20-40% band, latency is high, and coverage regressed
relative to Step 2. Before running the full 30-query `v1` eval, tune Reflector
strictness and second-pass keyword generation so loops target the actual missing
topic set instead of adjacent generic angles.

## Phase 3 Step 6 Full Eval Attempt (filter + embedder + reflector)

Run: `phase3-full` on dataset `v1`, attempted 2026-06-13. The run completed
7/30 queries and was halted because XHS repeatedly consumed roughly one minute
per attempted keyword before returning `DataFetchError` / 0 rows. With the
current browser lock, that slow XHS failure serializes ahead of Zhihu; combined
with frequent reflection, hard queries took about 8 minutes each.

Run config:

- Judge model: `dashscope/qwen-plus`
- `MAX_ITERATIONS=2`
- `DEFAULT_PLATFORMS=xhs,zhihu`
- `MEDIACRAWLER_MAX_KEYWORDS_PER_RUN=1`
- `MEDIACRAWLER_MAX_POSTS_PER_KEYWORD=5`
- `MEDIACRAWLER_COMMENTS_DURING_SEARCH=false`
- `MEDIACRAWLER_FETCH_COMMENTS_TOP_N=0`

Artifact: `data/eval/phase3-full-v1-results.json`

Aggregate over completed rows:

| Stage | Rows | Topic Coverage | Citation Density | Reflection Trigger Rate | Max-Iteration Rate | Avg Latency |
|---|---:|---:|---:|---:|---:|---:|
| `phase1-passthrough` first 7 | 7 | 0.40 | 1.52 | 0% | 0% | 49.6s |
| `phase3-full` partial | 7 | 0.60 | 1.37 | 85.7% | 71.4% | 229.1s |

Per-query comparison:

| Query ID | Phase 1 Coverage | Phase 3 Coverage | Delta | Citation Density | Reflection | Latency |
|---|---:|---:|---:|---:|---:|---:|
| `jp_visa_001` | 0.40 | 0.80 | +0.40 | 1.20 | yes | 114.8s |
| `medical_001` | 0.60 | 0.60 | +0.00 | 2.00 | yes | 147.1s |
| `rental_001` | 0.80 | 0.60 | -0.20 | 1.40 | no | 50.9s |
| `edu_001` | 0.20 | 0.60 | +0.40 | 1.00 | yes | 142.1s |
| `electronics_001` | 0.20 | 0.60 | +0.40 | 1.00 | yes | 146.4s |
| `renovation_001` | 0.60 | 0.40 | -0.20 | 2.00 | yes | 498.2s |
| `travel_001` | 0.00 | 0.60 | +0.60 | 1.00 | yes | 504.7s |

Reflection loop delta on the completed rows: mean topic coverage improved by
+0.20 against the Phase 1 baseline for the same 7 queries, with positive deltas
on `jp_visa_001`, `edu_001`, `electronics_001`, and `travel_001`. This satisfies
the "state the measured delta on at least 3 queries" learning objective, but it
does not satisfy the production target because the cost is too high: reflection
triggered on 6/7 completed rows and maxed out on 5/7.

Operational blocker found during this run:

- XHS contributed no useful rows in the completed full-run attempt; every visible
  XHS search path ended in `DataFetchError` / 0 rows.
- The slow XHS failure path dominates latency because browser access is locked
  across platform configuration and crawler execution to avoid the global
  MediaCrawler config race.
- `MAX_ITERATIONS=2` means up to 3 crawl passes (`iteration=0`, `1`, `2`), so a
  hard query can multiply the slow platform failure by three.

Code fix made during the run: Planner LLM output can use
`expected_depth="medium"`. The Planner now normalizes this to `deep` before
constructing `SearchPlan`; the regression test is
`test_planner_normalizes_medium_expected_depth`.

Step 6 full-run conclusion: the graph is functional and the Reflector can improve
coverage on several queries, but the full 30-query benchmark is blocked by XHS
availability/timeout behavior and over-eager reflection. Before rerunning all 30
queries, either restore fast XHS search or add an eval-time platform circuit
breaker, then tune Reflector so trigger rate falls toward the 20-40% target.
