"""
Synthesizer Agent Node.

Responsibility: Convert filtered corpus → structured Report with verbatim citations.

Critical rule: Every claim must be backed by a citation from the corpus.
Model: deepseek-chat (development) / claude-3-5-sonnet (demos)
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from urllib.parse import urlparse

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
    WebCitation,
    WebSourceType,
)

logger = structlog.get_logger(__name__)
settings = get_settings()

_VALID_PLATFORMS = frozenset(p.value for p in Platform)
_PLATFORM_URL_HINTS = {
    Platform.XHS.value: ("xiaohongshu.com", "xhslink.com"),
    Platform.ZHIHU.value: ("zhihu.com",),
    Platform.TIEBA.value: ("tieba.baidu.com",),
    Platform.BILIBILI.value: ("bilibili.com", "b23.tv"),
    Platform.WEIBO.value: ("weibo.com",),
}

SYNTHESIZER_SYSTEM_PROMPT = """\
You are an expert research synthesizer for Chinese UGC content.
You produce structured "避雷" (pitfall avoidance) reports in Chinese.

Rules:
1. Every section MUST have at least 1 citation from UGC corpus or web evidence.
2. Citations must use verbatim short quotes (≤80 chars) from the original content.
3. Risk levels: "high" = serious consequence (visa rejection, financial loss, health risk),
   "medium" = moderate inconvenience, "low" = minor annoyance.
4. The summary should be 2-3 sentences in Chinese.
5. recommended_action should be a concrete, actionable step.
6. Do NOT introduce causes, temperatures, ingredients, or procedural advice that is not explicitly supported by the corpus.
7. If the corpus is sparse or mixed-quality, produce fewer sections and state the evidence limitation in the summary.
8. Phrase causal explanations as "用户提到/帖子显示/可能与...有关" unless the corpus explicitly proves the cause.
9. If clarification_context says the question lacks user-specific details, mention in the summary that the
   report is based on the assumed scope and avoid one-size-fits-all conclusions.
10. Keep UGC and web evidence separate:
   - citations = lived user evidence from posts/comments.
   - web_citations = official/news/blog/agency/forum evidence from web documents.
   Do not treat UGC anecdotes as policy. Do not treat agency/blog pages as official sources.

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
      "web_citations": [
        {
          "source_name": "...",
          "source_type": "official|news|blog|agency|forum|unknown",
          "title": "...",
          "excerpt": "...",
          "url": "...",
          "trust_score": 0.0
        }
      ],
      "recommended_action": "..."
    }
  ]
}
"""


def _strip_json_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
    return raw.strip()


def _load_report_json(raw: str) -> dict:
    return json.loads(_strip_json_fences(raw), strict=False)


async def _repair_report_json(llm, raw: str) -> dict:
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
            "content": f"Repair this report JSON so Python json.loads can parse it:\n{raw}",
        },
    ])
    repaired = response.content if hasattr(response, "content") else str(response)
    return _load_report_json(repaired)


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


def _build_web_context(state: GraphState) -> str:
    """Serialize web corpus separately from UGC evidence."""
    corpus = state.get("web_corpus")
    if corpus is None or not corpus.documents:
        return "No web evidence available."

    lines = []
    for doc in corpus.documents[:10]:
        lines.append(
            f"[WEB:{doc.source_type.value}:{doc.source_name}] {doc.title} "
            f"(trust={doc.trust_score:.2f})"
        )
        if doc.snippet:
            lines.append(f"  Snippet: {doc.snippet[:240]}")
        lines.append(f"  URL: {doc.url}")
        lines.append(f"  Content: {doc.content[:700]}")
    return "\n".join(lines)


def _build_session_context(state: GraphState) -> str:
    """Serialize prior topic evidence saved in the local workspace."""
    context = state.get("evidence_context") or ""
    return context if context else "No prior session evidence available."


def _parse_citation(c: dict) -> Citation | None:
    excerpt = c.get("excerpt") or c.get("quote") or c.get("text") or c.get("content") or ""
    if not excerpt:
        logger.warning("synthesizer_citation_missing_excerpt", citation_keys=list(c.keys()))

    platform_raw = str(c.get("platform") or "").lower().strip()
    if platform_raw not in _VALID_PLATFORMS:
        logger.warning("synthesizer_invalid_citation_platform", platform=platform_raw, keys=list(c.keys()))
        return None
    url = str(c.get("url") or "")
    if not _citation_url_matches_platform(platform_raw, url):
        logger.warning("synthesizer_invalid_citation_url", platform=platform_raw, url=url)
        return None

    return Citation(
        platform=Platform(platform_raw),
        author_pseudonym=str(c.get("author_pseudonym") or "匿名用户"),
        excerpt=str(excerpt)[:80],
        url=url,
        upvotes=c.get("upvotes"),
    )


def _citation_url_matches_platform(platform: str, url: str) -> bool:
    if not url:
        return True
    host = urlparse(url).netloc.lower()
    hints = _PLATFORM_URL_HINTS.get(platform, ())
    return any(hint in host for hint in hints)


def _maybe_misclassified_web_citation(c: dict) -> WebCitation | None:
    """Recover web sources the LLM wrongly placed in the UGC citations array."""
    platform_raw = str(c.get("platform") or "").lower().strip()
    if platform_raw in _VALID_PLATFORMS:
        return None
    if not (c.get("source_name") or c.get("source_type") or c.get("title") or platform_raw):
        return None

    return _parse_web_citation(
        {
            "source_name": c.get("source_name") or c.get("platform") or c.get("author_pseudonym"),
            "source_type": c.get("source_type", WebSourceType.UNKNOWN.value),
            "title": c.get("title") or c.get("author_pseudonym") or "",
            "excerpt": c.get("excerpt") or c.get("quote") or c.get("text") or c.get("content"),
            "url": c.get("url"),
            "trust_score": c.get("trust_score", 0.5),
        }
    )


def _parse_section_citations(section: dict) -> tuple[list[Citation], list[WebCitation]]:
    ugc_citations: list[Citation] = []
    web_citations = [_parse_web_citation(c) for c in section.get("web_citations", [])]

    for raw in section.get("citations", []):
        parsed = _parse_citation(raw)
        if parsed is not None:
            ugc_citations.append(parsed)
            continue
        recovered = _maybe_misclassified_web_citation(raw)
        if recovered is not None:
            web_citations.append(recovered)

    return ugc_citations, web_citations


def _parse_web_citation(c: dict) -> WebCitation:
    excerpt = c.get("excerpt") or c.get("quote") or c.get("text") or c.get("content") or ""
    if not excerpt:
        logger.warning("synthesizer_web_citation_missing_excerpt", citation_keys=list(c.keys()))

    source_type_raw = c.get("source_type") or WebSourceType.UNKNOWN.value
    try:
        source_type = WebSourceType(source_type_raw)
    except ValueError:
        logger.warning("synthesizer_unknown_web_source_type", source_type=source_type_raw)
        source_type = WebSourceType.UNKNOWN

    return WebCitation(
        source_name=str(c.get("source_name") or "Unknown source"),
        source_type=source_type,
        title=str(c.get("title") or ""),
        excerpt=str(excerpt)[:120],
        url=str(c.get("url") or ""),
        trust_score=c.get("trust_score", 0.5),
    )


def _build_clarification_context(state: GraphState) -> str:
    assessment = state.get("clarification_assessment")
    if not assessment:
        return "No clarification context."

    questions = [
        f"- {q.field}: {q.question} ({q.why_it_matters})"
        for q in assessment.clarification_questions
    ]
    return "\n".join(
        [
            f"is_specific_enough: {assessment.is_specific_enough}",
            f"specificity_score: {assessment.specificity_score}",
            f"missing_dimensions: {', '.join(assessment.missing_dimensions)}",
            f"assumed_scope: {'; '.join(assessment.assumed_scope)}",
            "clarification_questions:",
            *questions,
        ]
    )


async def synthesizer_node(state: GraphState) -> GraphState:
    """Generate the structured report from the filtered corpus."""
    plan = state["current_plan"]
    corpus = state["filtered_corpus"]
    web_corpus = state.get("web_corpus")

    if corpus is None:
        raise ValueError("synthesizer_node called without filtered_corpus")

    if not corpus.posts and not corpus.comments and not (web_corpus and web_corpus.documents):
        report = Report(
            title="证据不足，暂不生成避雷结论",
            summary="本次检索没有获得可用的用户帖子或评论，因此不能可靠总结避雷结论。建议扩大或调整关键词后再试。",
            sections=[],
            clarification_questions=state.get("clarification_assessment").clarification_questions
            if state.get("clarification_assessment")
            else [],
            scope_note="; ".join(state.get("clarification_assessment").assumed_scope)
            if state.get("clarification_assessment")
            else "",
            sources_used=0,
            web_sources_used=0,
            generated_at=datetime.now(tz=UTC),
        )
        return {**state, "report": report}

    logger.info(
        "synthesizer_node_start",
        posts=len(corpus.posts),
        comments=len(corpus.comments),
        web_documents=len(web_corpus.documents) if web_corpus else 0,
    )

    corpus_context = _build_corpus_context(state)
    web_context = _build_web_context(state)
    session_context = _build_session_context(state)
    clarification_context = _build_clarification_context(state)
    user_msg = (
        f"User query: {state['user_query']}\n"
        f"Refined intent: {plan.refined_intent if plan else 'N/A'}\n\n"
        f"Clarification context:\n{clarification_context}\n\n"
        f"Prior session evidence:\n{session_context}\n\n"
        f"UGC corpus:\n{corpus_context}\n\n"
        f"Web evidence:\n{web_context}"
    )

    llm = get_llm(settings.llm_synthesizer_model)
    response = await llm.ainvoke([
        {"role": "system", "content": SYNTHESIZER_SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ])

    raw = response.content if hasattr(response, "content") else str(response)
    try:
        report_dict = _load_report_json(raw)
    except json.JSONDecodeError as exc:
        logger.warning("synthesizer_json_parse_failed", error=str(exc))
        report_dict = await _repair_report_json(llm, raw)

    sections = []
    for s in report_dict.get("sections", []):
        ugc_citations, web_citations = _parse_section_citations(s)
        sections.append(
            ReportSection(
                heading=s["heading"],
                risk_level=s["risk_level"],
                description=s["description"],
                citations=ugc_citations,
                web_citations=web_citations,
                recommended_action=s["recommended_action"],
            )
        )

    report = Report(
        title=report_dict["title"],
        summary=report_dict["summary"],
        sections=sections,
        clarification_questions=state.get("clarification_assessment").clarification_questions
        if state.get("clarification_assessment")
        else [],
        scope_note="; ".join(state.get("clarification_assessment").assumed_scope)
        if state.get("clarification_assessment")
        else "",
        sources_used=len(corpus.posts) + len(corpus.comments) + (len(web_corpus.documents) if web_corpus else 0),
        web_sources_used=len(web_corpus.documents) if web_corpus else 0,
        generated_at=datetime.now(tz=UTC),
    )

    logger.info("synthesizer_node_done", sections=len(sections))

    trace_event = TraceEvent(
        type=TraceEventType.TOKEN,
        payload={"preview": report.summary[:100]},
    )

    return {**state, "report": report, "trace_events": state["trace_events"] + [trace_event]}
