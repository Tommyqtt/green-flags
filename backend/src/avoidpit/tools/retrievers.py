"""
Hybrid retriever: BM25 keyword search + Qdrant vector search.

Used in Phase 3 for comment deduplication and semantic search
before passing content to the Synthesizer.
"""

from __future__ import annotations

import structlog

from avoidpit.schemas import Comment, Post

logger = structlog.get_logger(__name__)


class HybridRetriever:
    """BM25 + dense vector retrieval over posts and comments.

    Phase 1: returns input unchanged (passthrough).
    Phase 3: plugs in Qdrant + bge-large-zh-v1.5 embeddings.
    """

    async def deduplicate_comments(self, comments: list[Comment]) -> list[Comment]:
        """Remove near-duplicate comments using embedding similarity.

        TODO (Phase 3): encode all comments → upsert to Qdrant →
        query for near-duplicates (cosine > 0.92) → keep highest-upvote copy.
        """
        logger.debug("dedup_passthrough", count=len(comments))
        return comments

    async def rerank(self, query: str, items: list[Post | Comment], top_k: int = 50) -> list[Post | Comment]:
        """Rerank items by relevance to query.

        TODO (Phase 3): use Cohere rerank or cross-encoder.
        """
        return items[:top_k]
