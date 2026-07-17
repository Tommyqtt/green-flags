"""Canonical Markdown renderer for final 避雷 reports."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from greenflags.schemas import Citation, ClarificationQuestion, Report, ReportSection, WebCitation

RISK_LABELS = {
    "high": "High",
    "medium": "Medium",
    "low": "Low",
}

RISK_CHINESE = {
    "high": "高风险",
    "medium": "中风险",
    "low": "低风险",
}


def report_payload_with_markdown(report: Report | Mapping[str, Any]) -> dict[str, Any]:
    """Return the JSON payload expected by clients, including canonical Markdown."""
    if isinstance(report, Report):
        payload = report.model_dump(mode="json")
    else:
        payload = dict(report)
    payload["markdown"] = render_report_markdown(payload)
    return payload


def render_report_markdown(report: Report | Mapping[str, Any]) -> str:
    """Render a structured report as a user-facing Markdown artifact."""
    normalized = _normalize_report(report)
    sections = normalized["sections"]
    citations = _flatten_citations(sections)
    web_citations = _flatten_web_citations(sections)
    risk_counts = Counter(section["risk_level"] for section in sections)
    platform_counts = Counter(citation["platform"] for citation in citations)
    web_source_counts = Counter(citation["source_type"] for citation in web_citations)

    lines: list[str] = [
        f"# {normalized['title']}",
        "",
        f"**Generated:** {_format_generated_at(normalized['generated_at'])}  ",
        f"**Sources reviewed:** {normalized['sources_used']}  ",
        f"**Cited excerpts:** {len(citations)}",
        f"**Web cited excerpts:** {len(web_citations)}",
        "",
        "## Executive Summary",
        "",
        normalized["summary"] or "本次没有生成摘要。",
        "",
    ]

    if normalized["scope_note"]:
        lines.extend([
            "> **Scope note:** " + normalized["scope_note"],
            "",
        ])

    lines.extend(_evidence_snapshot(normalized, risk_counts, platform_counts, web_source_counts, citations, web_citations))
    lines.extend(_risk_distribution_chart(risk_counts))
    lines.extend(_risk_matrix(sections))
    lines.extend(_findings(sections))
    lines.extend(_open_questions(normalized["clarification_questions"]))
    lines.extend(_source_appendix(citations, web_citations))
    lines.extend(_method_notes())

    return "\n".join(lines).rstrip() + "\n"


def _normalize_report(report: Report | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(report, Report):
        report_dict = report.model_dump(mode="json")
    else:
        report_dict = dict(report)

    return {
        "title": str(report_dict.get("title") or "避雷报告"),
        "summary": str(report_dict.get("summary") or ""),
        "scope_note": str(report_dict.get("scope_note") or ""),
        "sources_used": int(report_dict.get("sources_used") or 0),
        "web_sources_used": int(report_dict.get("web_sources_used") or 0),
        "generated_at": report_dict.get("generated_at"),
        "sections": [_normalize_section(section) for section in report_dict.get("sections", [])],
        "clarification_questions": [
            _normalize_question(question)
            for question in report_dict.get("clarification_questions", [])
        ],
    }


def _normalize_section(section: ReportSection | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(section, ReportSection):
        section_dict = section.model_dump(mode="json")
    else:
        section_dict = dict(section)

    risk_level = str(section_dict.get("risk_level") or "medium").lower()
    if risk_level not in RISK_LABELS:
        risk_level = "medium"

    return {
        "heading": str(section_dict.get("heading") or "未命名风险"),
        "risk_level": risk_level,
        "description": str(section_dict.get("description") or ""),
        "recommended_action": str(section_dict.get("recommended_action") or ""),
        "citations": [
            _normalize_citation(citation)
            for citation in section_dict.get("citations", [])
        ],
        "web_citations": [
            _normalize_web_citation(citation)
            for citation in section_dict.get("web_citations", [])
        ],
    }


def _normalize_citation(citation: Citation | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(citation, Citation):
        citation_dict = citation.model_dump(mode="json")
    else:
        citation_dict = dict(citation)

    platform = citation_dict.get("platform") or "unknown"
    if hasattr(platform, "value"):
        platform = platform.value

    return {
        "platform": str(platform),
        "author_pseudonym": str(citation_dict.get("author_pseudonym") or "匿名用户"),
        "excerpt": str(citation_dict.get("excerpt") or ""),
        "url": str(citation_dict.get("url") or ""),
        "upvotes": citation_dict.get("upvotes"),
    }


def _normalize_web_citation(citation: WebCitation | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(citation, WebCitation):
        citation_dict = citation.model_dump(mode="json")
    else:
        citation_dict = dict(citation)

    source_type = citation_dict.get("source_type") or "unknown"
    if hasattr(source_type, "value"):
        source_type = source_type.value

    return {
        "source_name": str(citation_dict.get("source_name") or "Unknown source"),
        "source_type": str(source_type),
        "title": str(citation_dict.get("title") or ""),
        "excerpt": str(citation_dict.get("excerpt") or ""),
        "url": str(citation_dict.get("url") or ""),
        "trust_score": citation_dict.get("trust_score", 0.5),
    }


def _normalize_question(question: ClarificationQuestion | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(question, ClarificationQuestion):
        question_dict = question.model_dump(mode="json")
    else:
        question_dict = dict(question)

    return {
        "field": str(question_dict.get("field") or ""),
        "question": str(question_dict.get("question") or ""),
        "why_it_matters": str(question_dict.get("why_it_matters") or ""),
    }


def _format_generated_at(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if value:
        return str(value)
    return "Unknown"


def _flatten_citations(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    citations: list[dict[str, Any]] = []
    for section_index, section in enumerate(sections, start=1):
        for citation in section["citations"]:
            citations.append({**citation, "section_index": section_index})
    return citations


def _flatten_web_citations(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    citations: list[dict[str, Any]] = []
    for section_index, section in enumerate(sections, start=1):
        for citation in section["web_citations"]:
            citations.append({**citation, "section_index": section_index})
    return citations


def _evidence_snapshot(
    report: dict[str, Any],
    risk_counts: Counter[str],
    platform_counts: Counter[str],
    web_source_counts: Counter[str],
    citations: list[dict[str, Any]],
    web_citations: list[dict[str, Any]],
) -> list[str]:
    platform_summary = ", ".join(
        f"{platform}: {count}"
        for platform, count in sorted(platform_counts.items())
    ) or "No cited platforms"
    web_source_summary = ", ".join(
        f"{source_type}: {count}"
        for source_type, count in sorted(web_source_counts.items())
    ) or "No cited web sources"
    risk_summary = ", ".join(
        f"{RISK_LABELS[risk]}: {risk_counts.get(risk, 0)}"
        for risk in ("high", "medium", "low")
    )

    return [
        "## Evidence Snapshot",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Sources reviewed | {report['sources_used']} |",
        f"| Web sources reviewed | {report['web_sources_used']} |",
        f"| Cited excerpts | {len(citations)} |",
        f"| Web cited excerpts | {len(web_citations)} |",
        f"| Findings | {len(report['sections'])} |",
        f"| Risk mix | {_escape_table_cell(risk_summary)} |",
        f"| Citation platforms | {_escape_table_cell(platform_summary)} |",
        f"| Web source types | {_escape_table_cell(web_source_summary)} |",
        "",
    ]


def _risk_distribution_chart(risk_counts: Counter[str]) -> list[str]:
    if not any(risk_counts.values()):
        return []

    return [
        "### Risk Distribution",
        "",
        "```mermaid",
        "pie showData",
        f'  "High": {risk_counts.get("high", 0)}',
        f'  "Medium": {risk_counts.get("medium", 0)}',
        f'  "Low": {risk_counts.get("low", 0)}',
        "```",
        "",
    ]


def _risk_matrix(sections: list[dict[str, Any]]) -> list[str]:
    lines = [
        "## Risk Matrix",
        "",
        "| # | Risk | Finding | Recommended action | Evidence |",
        "|---:|---|---|---|---:|",
    ]

    if not sections:
        lines.extend(["| - | - | 暂无可引用风险结论 | 建议扩大关键词后重试 | 0 |", ""])
        return lines

    for index, section in enumerate(sections, start=1):
        lines.append(
            "| "
            f"{index} | "
            f"{RISK_CHINESE[section['risk_level']]} | "
            f"{_escape_table_cell(section['heading'])} | "
            f"{_escape_table_cell(section['recommended_action'])} | "
        f"{len(section['citations']) + len(section['web_citations'])} |"
        )
    lines.append("")
    return lines


def _findings(sections: list[dict[str, Any]]) -> list[str]:
    lines = [
        "## Findings",
        "",
    ]

    if not sections:
        lines.extend([
            "没有足够证据生成风险章节。",
            "",
        ])
        return lines

    citation_index = 1
    web_citation_index = 1
    for section_index, section in enumerate(sections, start=1):
        refs: list[str] = []
        for _citation in section["citations"]:
            refs.append(f"[^{citation_index}]")
            citation_index += 1
        for _citation in section["web_citations"]:
            refs.append(f"[^w{web_citation_index}]")
            web_citation_index += 1

        citation_refs = " ".join(refs)
        lines.extend([
            f"### {section_index}. {section['heading']}",
            "",
            f"**Risk level:** {RISK_CHINESE[section['risk_level']]}  ",
            f"**Evidence:** {citation_refs or 'No citation attached'}",
            "",
            section["description"] or "暂无说明。",
            "",
        ])
        if section["recommended_action"]:
            lines.extend([
                "**Recommended action**",
                "",
                section["recommended_action"],
                "",
            ])

    return lines


def _open_questions(questions: list[dict[str, Any]]) -> list[str]:
    if not questions:
        return []

    lines = [
        "## Open Questions",
        "",
        "These details would make the next search pass more specific:",
        "",
    ]
    for question in questions:
        reason = f" — {question['why_it_matters']}" if question["why_it_matters"] else ""
        lines.append(f"- **{question['question']}**{reason}")
    lines.append("")
    return lines


def _source_appendix(citations: list[dict[str, Any]], web_citations: list[dict[str, Any]]) -> list[str]:
    lines = [
        "## Source Appendix",
        "",
    ]

    if not citations and not web_citations:
        lines.extend(["No citations were available for this report.", ""])
        return lines

    for index, citation in enumerate(citations, start=1):
        upvotes = ""
        if citation["upvotes"] is not None:
            upvotes = f", {citation['upvotes']} upvotes"
        url = citation["url"] or "#"
        lines.append(
            f"[^{index}]: [{citation['platform']}] "
            f"{citation['author_pseudonym']}{upvotes}: "
            f"\"{citation['excerpt']}\" "
            f"([source]({url}))"
        )
    for index, citation in enumerate(web_citations, start=1):
        url = citation["url"] or "#"
        trust_score = citation["trust_score"]
        lines.append(
            f"[^w{index}]: [{citation['source_type']}] "
            f"{citation['source_name']} / {citation['title']}, trust={trust_score}: "
            f"\"{citation['excerpt']}\" "
            f"([source]({url}))"
        )
    lines.append("")
    return lines


def _method_notes() -> list[str]:
    return [
        "## Method Notes",
        "",
        "| Step | What this report preserves |",
        "|---|---|",
        "| Search | Query intent drives UGC retrieval and, when available, separate web evidence retrieval. |",
        "| Filter | Low-quality, promotional, off-topic, or weakly relevant items should be removed before synthesis. |",
        "| Synthesis | Findings are grouped by risk theme; UGC anecdotes and web/official sources remain distinct. |",
        "| Review | Risk level reflects consequence severity in the cited material, not a universal legal or medical judgment. |",
        "",
    ]


def _escape_table_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", "<br>")
