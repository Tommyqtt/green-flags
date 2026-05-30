# Evaluation Methodology

> Eval is what separates hobby projects from production-grade systems.

## Dataset

**Location**: `backend/src/greenflags/eval/datasets/v1.jsonl`

**Format**:
```jsonl
{"id":"jp_visa_001","query":"我想避雷办理日本签证","expected_topics":["拒签红线","材料造假","领区差异","代办机构","在职证明"],"min_citations":5,"domain":"visa"}
```

**Target**: 30–50 queries across 5–8 domains (visa, medical, rental, education, electronics, etc.)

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

A nightly GitHub Action runs eval on a frozen 10-query subset and posts results to README badge.

```yaml
# .github/workflows/nightly-eval.yml (Phase 3)
on:
  schedule:
    - cron: '0 2 * * *'  # 2am UTC daily
```

## Baseline (Phase 1, no filter/reflector)

| Metric | Baseline | Target (Phase 3) |
|---|---|---|
| Topic Coverage | TBD | ≥ 0.75 |
| Citation Density | TBD | ≥ 2.0 |
| Avg Latency | TBD | < 60s |
| Avg Cost | TBD | < ¥0.20 |

> Update this table after running the first eval in Phase 1.
