"""
Hybrid retriever: lexical rerank + future vector dedup.

Phase 3 will plug in Qdrant + embeddings; Phase 1 uses lexical relevance scoring.
"""

from __future__ import annotations

import structlog

from greenflags.schemas import Comment, Post, SearchPlan
from greenflags.tools.relevance import rank_comments, rank_posts, score_comment, score_post

logger = structlog.get_logger(__name__)


class HybridRetriever:
    """Lexical rerank over posts and comments with optional future vector dedup."""

    async def deduplicate_comments(self, comments: list[Comment]) -> list[Comment]:
        """Remove near-duplicate comments (lexical stub until Phase 3 embeddings)."""
        seen_content: set[str] = set()
        unique: list[Comment] = []
        for comment in comments:
            key = comment.content.strip()[:200]
            if not key or key in seen_content:
                continue
            seen_content.add(key)
            unique.append(comment)
        logger.debug("dedup_comments_done", before=len(comments), after=len(unique))
        return unique

    async def rerank(
        self,
        query: str,
        items: list[Post | Comment],
        top_k: int = 50,
        plan: SearchPlan | None = None,
    ) -> list[Post | Comment]:
        """Rerank items by lexical relevance to query + plan intent."""
        if not items:
            return []

        posts = [item for item in items if isinstance(item, Post)]
        comments = [item for item in items if isinstance(item, Comment)]

        ranked_posts = rank_posts(posts, user_query=query, plan=plan)
        ranked_comments = rank_comments(comments, user_query=query, plan=plan)

        merged: list[Post | Comment] = list(ranked_posts) + list(ranked_comments)
        merged.sort(
            key=lambda item: (
                score_post(item, user_query=query, plan=plan)
                if isinstance(item, Post)
                else score_comment(item, user_query=query, plan=plan)
            ),
            reverse=True,
        )
        return merged[:top_k]
