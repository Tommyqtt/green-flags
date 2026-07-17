"""Embedder / semantic dedup node.

Responsibility: remove near-duplicate comments before synthesis so the report
sees distinct evidence rather than repeated versions of the same warning.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Iterable

import structlog

from greenflags.agents.state import GraphState
from greenflags.config import get_settings
from greenflags.schemas import Comment, FilteredCorpus, TraceEvent, TraceEventType
from greenflags.storage.qdrant_client import ensure_collection, upsert_comments

logger = structlog.get_logger(__name__)
settings = get_settings()

DEDUP_THRESHOLD = 0.92
_embedding_model = None


def _get_embedding_model():
    global _embedding_model
    if _embedding_model is None:
        from fastembed import TextEmbedding

        _embedding_model = TextEmbedding(model_name=settings.embedding_model, lazy_load=True)
    return _embedding_model


def _embed_texts_sync(texts: Iterable[str]) -> list[list[float]]:
    model = _get_embedding_model()
    return [vector.tolist() for vector in model.embed(list(texts))]


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed text with the configured local FastEmbed model."""
    if not texts:
        return []
    return await asyncio.to_thread(_embed_texts_sync, texts)


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot / (left_norm * right_norm)


def _greedy_dedup(
    comments: list[Comment],
    vectors: list[list[float]],
    *,
    threshold: float = DEDUP_THRESHOLD,
) -> list[Comment]:
    """Keep comments whose max similarity to already-kept comments is below threshold.

    Candidates are considered in descending upvote order first, so a duplicate
    cluster keeps its strongest social signal. The returned comments are restored
    to the original filter/rerank order for the Synthesizer.
    """
    if len(comments) != len(vectors):
        raise ValueError("comments and vectors must have the same length")

    indexed = list(enumerate(zip(comments, vectors, strict=True)))
    indexed.sort(key=lambda item: (-(item[1][0].upvotes or 0), item[0]))

    kept: list[tuple[int, Comment, list[float]]] = []
    for original_index, (comment, vector) in indexed:
        max_similarity = max(
            (_cosine_similarity(vector, kept_vector) for _, _, kept_vector in kept),
            default=0.0,
        )
        if max_similarity < threshold:
            kept.append((original_index, comment, vector))

    kept.sort(key=lambda item: item[0])
    return [comment for _, comment, _ in kept]


async def _upsert_best_effort(
    comments: list[Comment],
    vectors: list[list[float]],
    state: GraphState,
) -> None:
    payloads = [
        {
            "platform": comment.platform.value,
            "comment_id": comment.comment_id,
            "parent_post_id": comment.parent_post_id,
            "author_pseudonym": comment.author_pseudonym,
            "upvotes": comment.upvotes,
            "session_id": state.get("session_id"),
            "topic_id": state.get("topic_id"),
            "run_id": state.get("run_id"),
        }
        for comment in comments
    ]
    await ensure_collection()
    await upsert_comments([comment.comment_id for comment in comments], vectors, payloads)


async def embedder_node(state: GraphState) -> GraphState:
    """Deduplicate filtered comments with local embeddings before synthesis."""
    corpus = state["filtered_corpus"]
    if corpus is None or not corpus.comments:
        return state

    try:
        vectors = await embed_texts([comment.content for comment in corpus.comments])
        kept_comments = _greedy_dedup(corpus.comments, vectors)
    except Exception as exc:
        logger.warning("embedder_node_failed", error=str(exc))
        return state

    try:
        await _upsert_best_effort(corpus.comments, vectors, state)
    except Exception as exc:
        logger.warning("embedder_qdrant_upsert_failed", error=str(exc))

    deduped: FilteredCorpus = corpus.model_copy(update={"comments": kept_comments})
    logger.info("embedder_node_done", input=len(corpus.comments), kept=len(kept_comments))

    trace_event = TraceEvent(
        type=TraceEventType.TOOL_RESULT,
        payload={"dedup_input_comments": len(corpus.comments), "dedup_kept_comments": len(kept_comments)},
    )
    return {
        **state,
        "filtered_corpus": deduped,
        "trace_events": state["trace_events"] + [trace_event],
    }
