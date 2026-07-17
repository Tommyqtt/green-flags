"""Deterministic WebRAG evidence-impact experiments.

This module does not judge final prose quality. It answers a narrower question:
does adding web evidence increase the set of expected risk/process topics that
the evidence pool can support?
"""

from __future__ import annotations

import json
import statistics
from datetime import UTC, datetime
from typing import Any

from greenflags.eval.runner import FIXTURES_DIR, load_corpus_fixtures, load_dataset
from greenflags.schemas import (
    Citation,
    RawCorpus,
    Report,
    ReportSection,
    WebCitation,
    WebCorpus,
    WebDocument,
)


def load_web_fixtures(stem: str) -> dict[str, WebCorpus]:
    """Load cached web evidence fixtures keyed by eval query id."""
    path = FIXTURES_DIR / f"{stem}_web.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"Web fixture not found: {path}")

    fixtures: dict[str, WebCorpus] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        fixtures[row["query_id"]] = WebCorpus(
            documents=[WebDocument.model_validate(doc) for doc in row.get("documents", [])]
        )
    return fixtures


def raw_corpus_text(corpus: RawCorpus) -> str:
    """Flatten UGC posts/comments into comparable evidence text."""
    parts = []
    for post in corpus.posts:
        parts.extend([post.title, post.content])
    for comment in corpus.comments:
        parts.append(comment.content)
    return "\n".join(parts)


def web_corpus_text(corpus: WebCorpus) -> str:
    """Flatten web documents into comparable evidence text."""
    parts = []
    for doc in corpus.documents:
        parts.extend([doc.title, doc.source_name, doc.snippet, doc.content])
    return "\n".join(parts)


def score_topic_coverage(expected_topics: list[str], evidence_text: str) -> dict[str, Any]:
    """Score exact topic-string coverage in an evidence pool."""
    found = [topic for topic in expected_topics if topic and topic in evidence_text]
    missing = [topic for topic in expected_topics if topic and topic not in evidence_text]
    denominator = len(expected_topics) or 1
    return {
        "coverage": len(found) / denominator,
        "found_topics": found,
        "missing_topics": missing,
    }


def report_text(report: Report) -> str:
    """Flatten a generated report into text for deterministic topic checks."""
    parts = [report.title, report.summary, report.scope_note]
    for section in report.sections:
        parts.extend([section.heading, section.description, section.recommended_action])
        for citation in section.citations:
            parts.append(citation.excerpt)
        for citation in section.web_citations:
            parts.extend([citation.title, citation.excerpt, citation.source_name])
    return "\n".join(parts)


def _excerpt_around_topic(text: str, topic: str, limit: int = 80) -> str:
    if topic not in text:
        return text[:limit]
    start = max(text.find(topic) - 24, 0)
    return text[start : start + limit]


def _ugc_citation_for_topic(corpus: RawCorpus, topic: str) -> Citation | None:
    for post in corpus.posts:
        text = f"{post.title}\n{post.content}"
        if topic in text:
            return Citation(
                platform=post.platform,
                author_pseudonym=post.author_pseudonym,
                excerpt=_excerpt_around_topic(text, topic),
                url=post.url,
                upvotes=post.upvotes,
            )
    for comment in corpus.comments:
        if topic in comment.content:
            return Citation(
                platform=comment.platform,
                author_pseudonym=comment.author_pseudonym,
                excerpt=_excerpt_around_topic(comment.content, topic),
                url="",
                upvotes=comment.upvotes,
            )
    return None


def _web_citation_for_topic(corpus: WebCorpus, topic: str) -> WebCitation | None:
    for doc in corpus.documents:
        text = f"{doc.title}\n{doc.source_name}\n{doc.snippet}\n{doc.content}"
        if topic in text:
            return WebCitation(
                source_name=doc.source_name,
                source_type=doc.source_type,
                title=doc.title,
                excerpt=_excerpt_around_topic(text, topic, limit=120),
                url=doc.url,
                trust_score=doc.trust_score,
            )
    return None


def build_extractive_report(
    *,
    query: str,
    expected_topics: list[str],
    ugc_corpus: RawCorpus,
    web_corpus: WebCorpus | None = None,
) -> Report:
    """Build a deterministic cited report from topics found in cached evidence.

    This is an eval instrument, not the production synthesizer. It lets us test
    whether answerable report content improves when web evidence is available.
    """
    web_corpus = web_corpus or WebCorpus()
    sections: list[ReportSection] = []

    for topic in expected_topics:
        ugc_citation = _ugc_citation_for_topic(ugc_corpus, topic)
        web_citation = _web_citation_for_topic(web_corpus, topic)
        if not ugc_citation and not web_citation:
            continue

        evidence_types = []
        if ugc_citation:
            evidence_types.append("UGC")
        if web_citation:
            evidence_types.append("web")
        evidence_label = " + ".join(evidence_types)
        description = f"证据中出现「{topic}」。来源类型：{evidence_label}。"
        recommended_action = f"围绕「{topic}」做核对；如果是网页来源，优先确认官方或高可信来源。"

        sections.append(
            ReportSection(
                heading=topic,
                risk_level="medium",
                description=description,
                citations=[ugc_citation] if ugc_citation else [],
                web_citations=[web_citation] if web_citation else [],
                recommended_action=recommended_action,
            )
        )

    found_topics = [section.heading for section in sections]
    missing_topics = [topic for topic in expected_topics if topic not in found_topics]
    summary = (
        f"本次可生成 {len(found_topics)} 个有证据支撑的主题；"
        f"仍缺少 {len(missing_topics)} 个主题。"
    )

    return Report(
        title=f"{query}：可证据化避雷报告",
        summary=summary,
        sections=sections,
        scope_note="deterministic extractive eval report",
        sources_used=len(ugc_corpus.posts) + len(ugc_corpus.comments) + len(web_corpus.documents),
        web_sources_used=len(web_corpus.documents),
        generated_at=datetime.now(UTC),
    )


def compare_web_evidence_coverage(dataset: str = "web_impact_v1", fixture: str | None = None) -> dict[str, Any]:
    """Compare UGC-only vs UGC+web evidence coverage for a cached fixture set."""
    fixture_stem = fixture or dataset
    items = load_dataset(dataset)
    ugc_fixtures = load_corpus_fixtures(fixture_stem)
    web_fixtures = load_web_fixtures(fixture_stem)

    rows = []
    for item in items:
        query_id = item["id"]
        expected_topics = item.get("expected_topics", [])
        ugc_text = raw_corpus_text(ugc_fixtures[query_id])
        web_text = web_corpus_text(web_fixtures.get(query_id, WebCorpus()))

        ugc_score = score_topic_coverage(expected_topics, ugc_text)
        web_score = score_topic_coverage(expected_topics, web_text)
        combined_score = score_topic_coverage(expected_topics, f"{ugc_text}\n{web_text}")

        rows.append(
            {
                "query_id": query_id,
                "query": item["query"],
                "domain": item.get("domain", ""),
                "expected_topics": expected_topics,
                "ugc_coverage": ugc_score["coverage"],
                "web_only_coverage": web_score["coverage"],
                "combined_coverage": combined_score["coverage"],
                "coverage_delta": combined_score["coverage"] - ugc_score["coverage"],
                "ugc_found_topics": ugc_score["found_topics"],
                "web_found_topics": web_score["found_topics"],
                "combined_found_topics": combined_score["found_topics"],
                "remaining_missing_topics": combined_score["missing_topics"],
                "web_documents": len(web_fixtures.get(query_id, WebCorpus()).documents),
            }
        )

    mean_ugc = statistics.mean(row["ugc_coverage"] for row in rows) if rows else 0.0
    mean_combined = statistics.mean(row["combined_coverage"] for row in rows) if rows else 0.0

    return {
        "stage": "webrag-evidence-coverage",
        "dataset": dataset,
        "fixture": fixture_stem,
        "generated_at": datetime.now(UTC).isoformat(),
        "query_count": len(rows),
        "mean_ugc_coverage": mean_ugc,
        "mean_combined_coverage": mean_combined,
        "mean_coverage_delta": mean_combined - mean_ugc,
        "improved_query_count": sum(1 for row in rows if row["coverage_delta"] > 0),
        "rows": rows,
    }


def compare_web_answer_coverage(dataset: str = "web_impact_v1", fixture: str | None = None) -> dict[str, Any]:
    """Compare deterministic report coverage for UGC-only vs UGC+web answers."""
    fixture_stem = fixture or dataset
    items = load_dataset(dataset)
    ugc_fixtures = load_corpus_fixtures(fixture_stem)
    web_fixtures = load_web_fixtures(fixture_stem)

    rows = []
    for item in items:
        query_id = item["id"]
        expected_topics = item.get("expected_topics", [])
        ugc_corpus = ugc_fixtures[query_id]
        web_corpus = web_fixtures.get(query_id, WebCorpus())

        ugc_report = build_extractive_report(
            query=item["query"],
            expected_topics=expected_topics,
            ugc_corpus=ugc_corpus,
        )
        combined_report = build_extractive_report(
            query=item["query"],
            expected_topics=expected_topics,
            ugc_corpus=ugc_corpus,
            web_corpus=web_corpus,
        )

        ugc_score = score_topic_coverage(expected_topics, report_text(ugc_report))
        combined_score = score_topic_coverage(expected_topics, report_text(combined_report))

        rows.append(
            {
                "query_id": query_id,
                "query": item["query"],
                "domain": item.get("domain", ""),
                "expected_topics": expected_topics,
                "ugc_answer_coverage": ugc_score["coverage"],
                "combined_answer_coverage": combined_score["coverage"],
                "answer_coverage_delta": combined_score["coverage"] - ugc_score["coverage"],
                "ugc_sections": len(ugc_report.sections),
                "combined_sections": len(combined_report.sections),
                "ugc_web_citations": sum(len(section.web_citations) for section in ugc_report.sections),
                "combined_web_citations": sum(len(section.web_citations) for section in combined_report.sections),
                "ugc_found_topics": ugc_score["found_topics"],
                "combined_found_topics": combined_score["found_topics"],
                "remaining_missing_topics": combined_score["missing_topics"],
            }
        )

    mean_ugc = statistics.mean(row["ugc_answer_coverage"] for row in rows) if rows else 0.0
    mean_combined = statistics.mean(row["combined_answer_coverage"] for row in rows) if rows else 0.0

    return {
        "stage": "webrag-answer-coverage",
        "dataset": dataset,
        "fixture": fixture_stem,
        "generated_at": datetime.now(UTC).isoformat(),
        "query_count": len(rows),
        "mean_ugc_answer_coverage": mean_ugc,
        "mean_combined_answer_coverage": mean_combined,
        "mean_answer_coverage_delta": mean_combined - mean_ugc,
        "improved_query_count": sum(1 for row in rows if row["answer_coverage_delta"] > 0),
        "rows": rows,
    }
