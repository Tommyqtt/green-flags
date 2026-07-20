# WebRAG Evidence Experiment

## Purpose

This experiment asks two engineering questions:

> Before building a live generic web-search agent, is there evidence that web
> evidence can add useful coverage beyond UGC evidence?

and:

> When we build a deterministic cited answer from the cached evidence, does the
> answer cover more expected topics with web evidence than without it?

It does **not** prove live LLM answer quality yet. It does prove that cached web
evidence improves both the evidence pool and a deterministic extractive report
for topics where official/process information matters.

## Reproducible Command

```bash
uv run python -m greenflags eval-webrag-evidence \
  --dataset web_impact_v1 \
  --out data/eval/webrag-evidence-results.json

uv run python -m greenflags eval-webrag-answer \
  --dataset web_impact_v1 \
  --out data/eval/webrag-answer-results.json
```

`data/` is gitignored, so the JSON artifact is local. The dataset and fixtures
are committed:

- `backend/src/greenflags/eval/datasets/web_impact_v1.jsonl`
- `backend/src/greenflags/eval/fixtures/web_impact_v1.jsonl`
- `backend/src/greenflags/eval/fixtures/web_impact_v1_web.jsonl`

## Evidence-Pool Result

Run date: 2026-06-19.

| Metric | Value |
|---|---:|
| Query count | 3 |
| Mean UGC-only evidence coverage | 0.40 |
| Mean UGC + web evidence coverage | 1.00 |
| Mean coverage delta | +0.60 |
| Queries improved | 3 / 3 |

Per-query result:

| Query ID | Domain | UGC Coverage | Combined Coverage | Delta | Web-only topics added |
|---|---|---:|---:|---:|---|
| `jp_visa_web_001` | visa | 0.40 | 1.00 | +0.60 | 官方材料清单, 领区管辖要求, 照片规格 |
| `rental_web_001` | rental | 0.40 | 1.00 | +0.60 | 租赁备案, 合同示范文本, 投诉渠道 |
| `medical_web_001` | medical | 0.40 | 1.00 | +0.60 | 医疗机构执业许可证, 医生执业资格, 投诉渠道 |

## Deterministic Answer Result

This second check builds two cited extractive reports for each query:

- UGC-only answer
- UGC + web answer

It then scores exact expected-topic coverage in the report artifact itself.

Run date: 2026-06-19.

| Metric | Value |
|---|---:|
| Query count | 3 |
| Mean UGC-only answer coverage | 0.40 |
| Mean UGC + web answer coverage | 1.00 |
| Mean answer coverage delta | +0.60 |
| Queries improved | 3 / 3 |

Per-query result:

| Query ID | Domain | UGC Answer Coverage | Combined Answer Coverage | Delta | UGC Sections | Combined Sections |
|---|---|---:|---:|---:|---:|---:|
| `jp_visa_web_001` | visa | 0.40 | 1.00 | +0.60 | 2 | 5 |
| `rental_web_001` | rental | 0.40 | 1.00 | +0.60 | 2 | 5 |
| `medical_web_001` | medical | 0.40 | 1.00 | +0.60 | 2 | 5 |

## Interpretation

The strongest signal is not that web sources replace UGC. They cover a different
kind of question:

- UGC finds lived-experience failures: bad agencies, hidden fees, refund fights,
  aftercare problems.
- Web evidence finds baseline facts: official material lists, license checks,
  complaint channels, contract templates, jurisdiction rules.

This supports adding WebRAG as a **separate evidence lane**, not merging web pages
into `Post` / `Comment`.

## Current Implementation

Added first-class web evidence schemas:

- `WebDocument`
- `WebCorpus`
- `WebCitation`
- `WebSourceType`

The report model now separates:

- `citations`: UGC evidence from posts/comments.
- `web_citations`: web evidence from official/news/blog/agency/forum sources.

The synthesizer prompt now receives separate `UGC corpus` and `Web evidence`
blocks and is instructed not to treat UGC anecdotes as policy or agency/blog
pages as official sources.

The live graph now includes a generic web-search lane:

```text
planner -> searcher -> web_searcher -> filter -> embedder -> synthesizer -> reflector
(historical note: an in-graph clarifier entry existed before the routing cleanup;
chat/API research graphs now enter at planner only)
```

The `web_searcher` node reads `SearchPlan.web_queries`, searches the public web
through the configured provider, extracts readable page text when possible, and
returns a separate `WebCorpus`. If a page blocks extraction but the search result
has a useful title/snippet, the node keeps that snippet as lower-depth web
evidence instead of dropping the result entirely.

Manual smoke command:

```bash
uv run python -m greenflags web-search "日本旅游签证 材料 官方" --limit 2 --json-output
```

The command runs only the live `web_searcher` node, so it is the fastest way to
verify generic web retrieval without needing MediaCrawler login state.

## Limits

The evidence results above are still deterministic fixture experiments:

- It does not prove live LLM final answer quality.
- They do not measure extraction quality, ranking quality, latency, or source
  trust calibration.
- It uses exact topic-string matching and deterministic extractive reports, so it
  is intentionally conservative and simple.

## Next Gate

The next useful gate is an end-to-end quality check:

1. Run the full graph with WebRAG enabled and disabled.
2. Compare:
   - UGC-only generated report
   - UGC + WebRAG generated report
3. Judge live final report quality with topic coverage, specificity, citation density,
   source-type separation, and latency.
