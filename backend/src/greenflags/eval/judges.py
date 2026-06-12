"""
LLM-as-judge scoring for eval runs.

Uses a DIFFERENT model than the one producing reports to avoid self-preference bias.
Default: reports = DeepSeek/Claude, judge = GPT-4o.
"""

from __future__ import annotations

import json
from typing import Any

import structlog

from greenflags.config import get_settings
from greenflags.llm.factory import get_judge_llm
from greenflags.schemas import Report

logger = structlog.get_logger(__name__)
settings = get_settings()

JUDGE_SYSTEM_PROMPT = """\
You are an objective evaluator of Chinese UGC research reports.
You will be given:
1. The user's original query
2. A list of expected topics the report should cover
3. The actual report (JSON)

Score the report on two metrics (0.0–1.0 each):
- topic_coverage: fraction of expected_topics found in the report
- specificity: how concrete and specific the report is (1.0 = very specific, 0.0 = vague platitudes)

Also count:
- total_citations: total number of citations across all sections
- citation_density: citations / number of sections

Respond ONLY with a JSON object (no markdown fences):
{
  "topic_coverage": 0.0-1.0,
  "specificity": 0.0-1.0,
  "total_citations": int,
  "citation_density": float,
  "found_topics": ["..."],
  "missing_topics": ["..."],
  "judge_notes": "one sentence"
}
"""


def _strip_json_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
    return raw.strip()


def _load_judge_json(raw: str) -> dict[str, Any]:
    return json.loads(_strip_json_fences(raw), strict=False)


async def _repair_judge_json(raw: str) -> dict[str, Any]:
    llm = get_judge_llm()
    response = await llm.ainvoke([
        {
            "role": "system",
            "content": (
                "You repair malformed JSON. Return ONLY one valid JSON object. "
                "Do not add facts, remove facts, or wrap the output in markdown."
            ),
        },
        {
            "role": "user",
            "content": f"Repair this judge JSON so Python json.loads can parse it:\n{raw}",
        },
    ])
    repaired = response.content if hasattr(response, "content") else str(response)
    return _load_judge_json(repaired)


async def score_report(
    query: str,
    expected_topics: list[str],
    min_citations: int,
    report: Report | None,
) -> dict[str, Any]:
    """Return judge scores for a report."""
    if report is None:
        return {
            "topic_coverage": 0.0,
            "specificity": 0.0,
            "total_citations": 0,
            "citation_density": 0.0,
            "found_topics": [],
            "missing_topics": expected_topics,
            "judge_notes": "No report generated",
        }

    report_json = json.dumps(report.model_dump(mode="json"), ensure_ascii=False)
    user_msg = (
        f"Query: {query}\n"
        f"Expected topics: {json.dumps(expected_topics, ensure_ascii=False)}\n"
        f"Report:\n{report_json}"
    )

    llm = get_judge_llm()
    response = await llm.ainvoke([
        {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ])

    raw = response.content if hasattr(response, "content") else str(response)
    try:
        return _load_judge_json(raw)
    except json.JSONDecodeError as exc:
        logger.warning("judge_json_parse_failed", error=str(exc))
        return await _repair_judge_json(raw)
