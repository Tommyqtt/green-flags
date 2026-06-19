"""Qdrant client for comment embedding + deduplication."""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

import structlog
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import Distance, VectorParams

from greenflags.config import get_settings

logger = structlog.get_logger(__name__)
settings = get_settings()

COMMENTS_COLLECTION = "greenflags_comments"
VECTOR_SIZE = settings.embedding_vector_size

_client: AsyncQdrantClient | None = None


def get_qdrant() -> AsyncQdrantClient:
    global _client
    if _client is None:
        _client = AsyncQdrantClient(url=settings.qdrant_url)
    return _client


async def ensure_collection() -> None:
    """Create the comments collection if it doesn't exist."""
    q = get_qdrant()
    collections = await q.get_collections()
    names = [c.name for c in collections.collections]

    if COMMENTS_COLLECTION not in names:
        await q.create_collection(
            collection_name=COMMENTS_COLLECTION,
            vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
        )
        logger.info("qdrant_collection_created", name=COMMENTS_COLLECTION)


async def upsert_comments(comment_ids: list[str], vectors: list[list[float]], payloads: list[dict]) -> None:
    """Upsert comment vectors into Qdrant.

    TODO (Phase 3): call this from the Embedder step between Filter and Synthesizer.
    """
    from qdrant_client.models import PointStruct

    q = get_qdrant()
    points = [
        PointStruct(id=str(uuid5(NAMESPACE_URL, comment_id)), vector=vec, payload=payload)
        for comment_id, vec, payload in zip(comment_ids, vectors, payloads, strict=True)
    ]
    await q.upsert(collection_name=COMMENTS_COLLECTION, points=points)
