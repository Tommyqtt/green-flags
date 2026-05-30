"""
Synthesizer Agent Node.

Responsibility: Convert filtered corpus → structured Report with verbatim citations.

Critical rule: Every claim must be backed by a citation from the corpus.
Model: deepseek-chat (development) / claude-3-5-sonnet (demos)
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import structlog

from greenflags.agents.state import GraphState
from greenflags.config import get_settings
from greenflags.llm.factory import get_llm
from greenflags.schemas import (
    Citation,
    Platform,
    Report,
    ReportSection,
    TraceEvent,
    TraceEventType,
)

logger = structlog.get_logger(__name__)
settings = get_settings()

SYNTHESIZER_SYSTEM_PROMPT = """\
You are an expert research synthesizer for Chinese UGC content.
You produce structured "避雷" (pitfall avoidance) reports in Chinese.

Rules:
1. Every section MUST have at least 1 citation from the provided corpus.
2. Citations must use verbatim short quotes (≤80 chars) from the original content.
3. Risk levels: "high" = serious consequence (visa rejection, financial loss, health risk),
   "medium" = moderate inconvenience, "low" = minor annoyance.
4. The summary should be 2-3 sentences in Chinese.
5. recommended_action should be a concrete, actionable step.

Respond ONLY with a JSON object (no markdown fences) matching this schema:
{
  "title": "...",
  "summary": "...",
  "sections": [
    {
      "heading": "...",
      "risk_level": "high|medium|low",
      "description": "...",
      "citations": [
        {
          "platform": "xhs|zhihu|tieba|bilibili|weibo",
          "author_pseudonym": "...",
          "excerpt": "...",
          "url": "...",
          "upvotes": null
        }
      ],
      "recommended_action": "..."
    }
  ]
}
"""


def _build_corpus_context(state: GraphState) -> str:
    """Serialize filtered corpus into a prompt-friendly string (relevance-ranked)."""
    corpus = state["filtered_corpus"]
    if corpus is None:
        return "No corpus available."

    # Corpus is already reranked in filter_node; take top slices in order.
    lines = []
    for post in corpus.posts[:30]:
        lines.append(f"[POST:{post.platform.value}:{post.post_id}] {post.author_pseudonym}: {post.content[:400]}")
        lines.append(f"  URL: {post.url}")

    for comment in corpus.comments[:80]:
        lines.append(
            f"  [COMMENT:{comment.platform.value}:{comment.comment_id}] "
            f"{comment.author_pseudonym}: {comment.content[:200]}"
        )

    return "\n".join(lines)


async def synthesizer_node(state: GraphState) -> GraphState:
    """Generate the structured report from the filtered corpus."""
    plan = state["current_plan"]
    corpus = state["filtered_corpus"]

    if corpus is None:
        raise ValueError("synthesizer_node called without filtered_corpus")

    logger.info(
        "synthesizer_node_start",
        posts=len(corpus.posts),
        comments=len(corpus.comments),
    )

    corpus_context = _build_corpus_context(state)
    user_msg = (
        f"User query: {state['user_query']}\n"
        f"Refined intent: {plan.refined_intent if plan else 'N/A'}\n\n"
        f"Corpus:\n{corpus_context}"
    )

    llm = get_llm(settings.llm_synthesizer_model)
    response = await llm.ainvoke([
        {"role": "system", "content": SYNTHESIZER_SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ])

    raw = response.content if hasattr(response, "content") else str(response)
    report_dict = json.loads(raw)

    sections = [
        ReportSection(
            heading=s["heading"],
            risk_level=s["risk_level"],
            description=s["description"],
            citations=[
                Citation(
                    platform=Platform(c["platform"]),
                    author_pseudonym=c["author_pseudonym"],
                    excerpt=c["excerpt"],
                    url=c["url"],
                    upvotes=c.get("upvotes"),
                )
                for c in s.get("citations", [])
            ],
            recommended_action=s["recommended_action"],
        )
        for s in report_dict.get("sections", [])
    ]

    report = Report(
        title=report_dict["title"],
        summary=report_dict["summary"],
        sections=sections,
        sources_used=len(corpus.posts) + len(corpus.comments),
        generated_at=datetime.now(tz=UTC),
    )

    logger.info("synthesizer_node_done", sections=len(sections))

    trace_event = TraceEvent(
        type=TraceEventType.TOKEN,
        payload={"preview": report.summary[:100]},
    )

    return {**state, "report": report, "trace_events": state["trace_events"] + [trace_event]}
