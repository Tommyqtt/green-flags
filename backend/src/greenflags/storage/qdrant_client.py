"""Qdrant client helpers for semantic evidence memory."""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

import structlog
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchValue,
    PayloadSchemaType,
    VectorParams,
)

from greenflags.config import get_settings
from greenflags.schemas import EvidenceChunk, PlanChunk, ReportChunk, RetrievalResult

logger = structlog.get_logger(__name__)
settings = get_settings()

COMMENTS_COLLECTION = "greenflags_comments"
UGC_CHUNKS_COLLECTION = "greenflags_ugc_chunks"
WEB_CHUNKS_COLLECTION = "greenflags_web_chunks"
REPORTS_COLLECTION = "greenflags_reports"
PLANS_COLLECTION = "greenflags_plans"
VECTOR_SIZE = settings.embedding_vector_size

_client: AsyncQdrantClient | None = None


def get_qdrant() -> AsyncQdrantClient:
    global _client
    if _client is None:
        _client = AsyncQdrantClient(url=settings.qdrant_url)
    return _client


async def ensure_named_collection(collection_name: str) -> None:
    """Create a vector collection if it does not exist."""

    q = get_qdrant()
    collections = await q.get_collections()
    names = [c.name for c in collections.collections]
    if collection_name not in names:
        await q.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
        )
        logger.info("qdrant_collection_created", name=collection_name)
    if collection_name in {
        UGC_CHUNKS_COLLECTION,
        WEB_CHUNKS_COLLECTION,
        REPORTS_COLLECTION,
        PLANS_COLLECTION,
    }:
        await q.create_payload_index(
            collection_name=collection_name,
            field_name="topic_id",
            field_schema=PayloadSchemaType.KEYWORD,
            wait=True,
        )


async def ensure_collection() -> None:
    """Create legacy comments collection if it does not exist."""

    await ensure_named_collection(COMMENTS_COLLECTION)


async def upsert_comments(comment_ids: list[str], vectors: list[list[float]], payloads: list[dict]) -> None:
    """Upsert legacy comment vectors into Qdrant."""

    from qdrant_client.models import PointStruct

    q = get_qdrant()
    points = [
        PointStruct(id=str(uuid5(NAMESPACE_URL, comment_id)), vector=vec, payload=payload)
        for comment_id, vec, payload in zip(comment_ids, vectors, payloads, strict=True)
    ]
    await q.upsert(collection_name=COMMENTS_COLLECTION, points=points)


async def upsert_evidence_chunks(chunks: list[EvidenceChunk], vectors: list[list[float]]) -> None:
    """Upsert typed evidence chunks into source-specific collections."""

    grouped: dict[str, list[tuple[EvidenceChunk, list[float]]]] = {}
    for chunk, vector in zip(chunks, vectors, strict=True):
        collection = WEB_CHUNKS_COLLECTION if chunk.source_type == "official_web" else UGC_CHUNKS_COLLECTION
        grouped.setdefault(collection, []).append((chunk, vector))

    for collection, pairs in grouped.items():
        await ensure_named_collection(collection)
        await _upsert_payload_models(
            collection,
            [(chunk.chunk_id, chunk.model_dump(mode="json"), vector) for chunk, vector in pairs],
        )


async def upsert_report_chunks(chunks: list[ReportChunk], vectors: list[list[float]]) -> None:
    await ensure_named_collection(REPORTS_COLLECTION)
    await _upsert_payload_models(
        REPORTS_COLLECTION,
        [(chunk.chunk_id, chunk.model_dump(mode="json"), vector) for chunk, vector in zip(chunks, vectors, strict=True)],
    )


async def upsert_plan_chunks(chunks: list[PlanChunk], vectors: list[list[float]]) -> None:
    await ensure_named_collection(PLANS_COLLECTION)
    await _upsert_payload_models(
        PLANS_COLLECTION,
        [(chunk.chunk_id, chunk.model_dump(mode="json"), vector) for chunk, vector in zip(chunks, vectors, strict=True)],
    )


async def search_topic_evidence(
    vector: list[float],
    *,
    topic_id: str,
    limit: int = 8,
) -> list[RetrievalResult]:
    """Retrieve same-topic UGC evidence by semantic similarity."""

    if not topic_id.strip():
        raise ValueError("topic_id is required for topic evidence retrieval")
    return await _search_collection(
        UGC_CHUNKS_COLLECTION,
        vector,
        limit=limit,
        topic_id=topic_id,
    )


async def search_cross_topic_patterns(vector: list[float], *, limit: int = 5) -> list[RetrievalResult]:
    """Retrieve cross-topic UGC patterns. Callers must label this in the UI."""

    return await _search_collection(UGC_CHUNKS_COLLECTION, vector, limit=limit)


async def search_official_sources(
    vector: list[float],
    *,
    topic_id: str | None = None,
    limit: int = 5,
) -> list[RetrievalResult]:
    return await _search_collection(WEB_CHUNKS_COLLECTION, vector, limit=limit, topic_id=topic_id)


async def search_prior_reports(
    vector: list[float],
    *,
    topic_id: str,
    limit: int = 3,
) -> list[RetrievalResult]:
    if not topic_id.strip():
        raise ValueError("topic_id is required for prior report retrieval")
    return await _search_collection(REPORTS_COLLECTION, vector, limit=limit, topic_id=topic_id)


async def search_successful_plans(
    vector: list[float],
    *,
    topic_id: str,
    limit: int = 3,
) -> list[RetrievalResult]:
    if not topic_id.strip():
        raise ValueError("topic_id is required for successful plan retrieval")
    return await _search_collection(
        PLANS_COLLECTION,
        vector,
        limit=limit,
        topic_id=topic_id,
    )


async def delete_topic_vectors(topic_ids: list[str]) -> None:
    """Remove every semantic-memory point associated with the topics."""

    if not topic_ids:
        return
    q = get_qdrant()
    collections = await q.get_collections()
    available = {collection.name for collection in collections.collections}
    targets = (
        UGC_CHUNKS_COLLECTION,
        WEB_CHUNKS_COLLECTION,
        REPORTS_COLLECTION,
        PLANS_COLLECTION,
    )
    for collection_name in targets:
        if collection_name not in available:
            continue
        for topic_id in topic_ids:
            await q.delete(
                collection_name=collection_name,
                points_selector=FilterSelector(filter=_topic_filter(topic_id)),
                wait=True,
            )


async def _upsert_payload_models(
    collection_name: str,
    items: list[tuple[str, dict, list[float]]],
) -> None:
    from qdrant_client.models import PointStruct

    if not items:
        return
    q = get_qdrant()
    points = [
        PointStruct(id=str(uuid5(NAMESPACE_URL, item_id)), vector=vector, payload=payload)
        for item_id, payload, vector in items
    ]
    await q.upsert(collection_name=collection_name, points=points)


async def _search_collection(
    collection_name: str,
    vector: list[float],
    *,
    limit: int,
    topic_id: str | None = None,
) -> list[RetrievalResult]:
    q = get_qdrant()
    query_filter = _topic_filter(topic_id)
    try:
        if hasattr(q, "query_points"):
            response = await q.query_points(
                collection_name=collection_name,
                query=vector,
                query_filter=query_filter,
                limit=limit,
                with_payload=True,
            )
            points = response.points
        else:
            points = await q.search(
                collection_name=collection_name,
                query_vector=vector,
                query_filter=query_filter,
                limit=limit,
                with_payload=True,
            )
    except Exception as exc:
        logger.info("qdrant_search_skipped", collection=collection_name, error=str(exc))
        return []
    return [_point_to_result(point) for point in points]


def _topic_filter(topic_id: str | None) -> Filter | None:
    if not topic_id:
        return None
    return Filter(
        must=[
            FieldCondition(
                key="topic_id",
                match=MatchValue(value=topic_id),
            )
        ]
    )


def _point_to_result(point: object) -> RetrievalResult:
    payload = getattr(point, "payload", {}) or {}
    return RetrievalResult(
        chunk_id=str(payload.get("chunk_id") or getattr(point, "id", "")),
        score=float(getattr(point, "score", 0.0) or 0.0),
        text=str(payload.get("text") or ""),
        source_type=str(payload.get("source_type") or ""),
        platform=str(payload.get("platform") or ""),
        url=str(payload.get("url") or ""),
        topic_id=str(payload.get("topic_id") or ""),
        run_id=str(payload.get("run_id") or ""),
        metadata=dict(payload.get("metadata") or {}),
    )
