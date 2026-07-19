"""Best-effort semantic memory over the local research workspace."""

from __future__ import annotations

import structlog

from greenflags.agents.embedder import embed_texts
from greenflags.schemas import (
    EvidenceChunk,
    PlanChunk,
    Report,
    ReportChunk,
    RetrievalResult,
    SearchPlan,
)
from greenflags.storage.qdrant_client import (
    search_official_sources,
    search_prior_reports,
    search_successful_plans,
    search_topic_evidence,
    upsert_evidence_chunks,
    upsert_plan_chunks,
    upsert_report_chunks,
)

logger = structlog.get_logger(__name__)


async def retrieve_relevant_context(
    *,
    query: str,
    topic_id: str,
    limit: int = 8,
) -> tuple[list[RetrievalResult], list[RetrievalResult], list[RetrievalResult]]:
    """Retrieve topic evidence, official sources, and prior artifacts for a chat turn."""

    if not topic_id.strip():
        raise ValueError("topic_id is required for contextual retrieval")
    try:
        vectors = await embed_texts([query])
        if not vectors:
            return [], [], []
        vector = vectors[0]
        topic_results = await search_topic_evidence(vector, topic_id=topic_id, limit=limit)
        official_results = await search_official_sources(vector, topic_id=topic_id, limit=4)
        report_results = await search_prior_reports(vector, topic_id=topic_id, limit=3)
        plan_results = await search_successful_plans(
            vector,
            topic_id=topic_id,
            limit=3,
        )
    except Exception as exc:
        logger.info("rag_retrieval_skipped", error=str(exc), topic_id=topic_id)
        return [], [], []
    return topic_results + official_results, report_results, plan_results


async def index_evidence_chunks(chunks: list[EvidenceChunk]) -> int:
    """Embed and upsert evidence chunks. Failures are non-fatal to research runs."""

    indexable = [chunk for chunk in chunks if chunk.text.strip()]
    if not indexable:
        return 0
    try:
        vectors = await embed_texts([chunk.text for chunk in indexable])
        await upsert_evidence_chunks(indexable, vectors)
    except Exception as exc:
        logger.info("rag_index_skipped", error=str(exc), chunk_count=len(indexable))
        return 0
    return len(indexable)


async def index_plan_chunk(plan: SearchPlan | None, *, topic_id: str, run_id: str) -> int:
    if plan is None:
        return 0
    text = "；".join(
        [
            plan.refined_intent,
            "关键词：" + " / ".join(
                ",".join(group.keywords) for group in plan.keyword_groups
            ),
            "主题实体：" + ",".join(plan.topic_entities),
            "避雷信号：" + ",".join(plan.pitfall_signals),
        ]
    )
    chunk = PlanChunk(
        chunk_id=f"plan:{run_id}",
        text=text,
        topic_id=topic_id,
        run_id=run_id,
        topic_entities=plan.topic_entities,
        pitfall_signals=plan.pitfall_signals,
        keyword_groups=plan.keyword_groups,
    )
    try:
        vectors = await embed_texts([chunk.text])
        await upsert_plan_chunks([chunk], vectors)
    except Exception as exc:
        logger.info("rag_plan_index_skipped", error=str(exc), run_id=run_id)
        return 0
    return 1


async def index_report_chunks(report: Report | None, *, topic_id: str, run_id: str) -> int:
    if report is None:
        return 0
    chunks: list[ReportChunk] = []
    for index, section in enumerate(report.sections):
        citation_urls = [citation.url for citation in section.citations]
        citation_urls.extend(citation.url for citation in section.web_citations)
        text = " ".join(
            part
            for part in (
                report.title,
                section.heading,
                section.description,
                section.recommended_action,
            )
            if part
        )
        chunks.append(
            ReportChunk(
                chunk_id=f"report:{run_id}:{index}",
                text=text,
                topic_id=topic_id,
                run_id=run_id,
                heading=section.heading,
                risk_level=section.risk_level,
                citation_urls=citation_urls,
            )
        )
    if not chunks:
        return 0
    try:
        vectors = await embed_texts([chunk.text for chunk in chunks])
        await upsert_report_chunks(chunks, vectors)
    except Exception as exc:
        logger.info("rag_report_index_skipped", error=str(exc), run_id=run_id)
        return 0
    return len(chunks)


def format_retrieved_context(results: list[RetrievalResult], *, max_items: int = 8) -> str:
    """Serialize retrieved evidence as compact, citation-bearing prompt context."""

    lines: list[str] = []
    for result in results[:max_items]:
        source = result.source_type or "memory"
        platform = f":{result.platform}" if result.platform else ""
        suffix = f" ({result.url})" if result.url else ""
        lines.append(f"[RAG:{source}{platform} score={result.score:.2f}] {result.text}{suffix}")
    return "\n".join(lines)
