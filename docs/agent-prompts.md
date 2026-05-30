# Agent Prompts — Version History

Full prompt text lives in `backend/src/greenflags/llm/prompts/`.
This document tracks changes and rationale.

## Prompt Files

| Agent | File | Model |
|---|---|---|
| Planner | `prompts/planner.md` | deepseek-chat |
| Filter | `prompts/filter.md` | deepseek-chat |
| Synthesizer | `prompts/synthesizer.md` | deepseek-chat / claude-3-5-sonnet |
| Reflector | `prompts/reflector.md` | deepseek-chat |

## Version History

### v0.1 — 2026-05-25 (Initial)

- **Planner**: Instructs model to generate colloquial Chinese keywords (避雷, 踩坑, 翻车, etc.)
  and output strict JSON. Reflection feedback path included.
- **Filter**: Batch classifier (20 items/call). Five categories: valuable / promotional / spam / off_topic / low_quality.
- **Synthesizer**: Enforces citations-required rule. Risk levels: high/medium/low.
  Every claim must map to a verbatim excerpt.
- **Reflector**: 4-dimension rubric (coverage, diversity, specificity, citation density).
  Produces score 0–1; threshold 0.75 for "sufficient".

## Prompt Engineering Notes

### Why colloquial keywords matter
Platform users don't search "签证材料注意事项" — they search "日签被拒原因" or "日本签证翻车".
The Planner prompt explicitly lists slang patterns to generate realistic, high-recall keywords.

### Why citations are non-negotiable
Without verbatim quotes, the Synthesizer hallucinates. Forcing citations in the schema
(and verifying they come from corpus content) is the primary hallucination defence.

### Reflection threshold = 0.75
Empirically, scores below 0.75 correspond to reports missing ≥2 expected topics.
Above 0.75, additional iterations produce diminishing returns.
The hard cap at 2 iterations prevents runaway cost.
