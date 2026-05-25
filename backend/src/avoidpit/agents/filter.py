"""
Filter Agent Node.

Responsibility: Remove noise (ads, spam, low-quality, off-topic content)
before passing the corpus to the Synthesizer.

Approach:
1. Heuristic pre-filter (length, emoji ratio, link density) — free
2. LLM batch classifier (20 items per call) — cheap model
"""

from __future__ import annotations

import json
import re
import structlog

from avoidpit.agents.state import GraphState
from avoidpit.config import get_settings
from avoidpit.llm.factory import get_llm
from avoidpit.schemas import (
    Comment,
    FilterDecision,
    FilteredCorpus,
    Post,
    TraceEvent,
    TraceEventType,
)

logger = structlog.get_logger(__name__)
settings = get_settings()

BATCH_SIZE = 20

FILTER_SYSTEM_PROMPT = """\
You are a content quality classifier for Chinese UGC posts and comments.
Your job: identify whether each item is "valuable" user experience content
or noise (promotional, spam, off-topic, low-quality).

Respond ONLY with a JSON array (no markdown fences), one object per item:
[
  { "item_id": "...", "category": "valuable|promotional|spam|off_topic|low_quality", "confidence": 0.0-1.0, "reason": "..." }
]
"""


def _heuristic_filter(content: str) -> bool:
    """Return True if item passes heuristic checks (worth sending to LLM)."""
    if len(content) < 10:
        return False
    # High link density suggests spam
    link_count = len(re.findall(r"http[s]?://", content))
    if link_count > 2:
        return False
    # Extreme emoji ratio suggests promotional
    emoji_count = len(re.findall(r"[\U00010000-\U0010ffff]", content))
    if len(content) > 0 and emoji_count / len(content) > 0.3:
        return False
    return True


async def _classify_batch(llm, items: list[dict]) -> list[FilterDecision]:
    """Run LLM classification on a batch of items."""
    prompt_items = json.dumps(items, ensure_ascii=False)
    user_msg = f"Classify these {len(items)} items:\n{prompt_items}"

    response = await llm.ainvoke([
        {"role": "system", "content": FILTER_SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ])
    raw = response.content if hasattr(response, "content") else str(response)

    decisions = []
    for d in json.loads(raw):
        decisions.append(FilterDecision(**d))
    return decisions


async def filter_node(state: GraphState) -> GraphState:
    """Heuristic + LLM filter of raw corpus."""
    corpus = state["raw_corpus"]
    if corpus is None:
        raise ValueError("filter_node called without raw_corpus")

    llm = get_llm(settings.llm_filter_model)

    # Flatten posts + comments into a single list for classification
    all_items: list[dict] = []
    for post in corpus.posts:
        if _heuristic_filter(post.content):
            all_items.append({"item_id": f"post:{post.post_id}", "content": post.content[:500]})
    for comment in corpus.comments:
        if _heuristic_filter(comment.content):
            all_items.append({"item_id": f"comment:{comment.comment_id}", "content": comment.content[:300]})

    # Batch classify
    all_decisions: list[FilterDecision] = []
    for i in range(0, len(all_items), BATCH_SIZE):
        batch = all_items[i : i + BATCH_SIZE]
        try:
            decisions = await _classify_batch(llm, batch)
            all_decisions.extend(decisions)
        except Exception as exc:
            logger.warning("filter_batch_failed", batch_start=i, error=str(exc))
            # On failure: mark the whole batch as valuable (fail open)
            for item in batch:
                all_decisions.append(
                    FilterDecision(item_id=item["item_id"], category="valuable", confidence=0.5, reason="classifier error")
                )

    valuable_ids = {d.item_id for d in all_decisions if d.category == "valuable"}

    filtered_posts = [p for p in corpus.posts if f"post:{p.post_id}" in valuable_ids]
    filtered_comments = [c for c in corpus.comments if f"comment:{c.comment_id}" in valuable_ids]
    retained = len(filtered_posts) + len(filtered_comments)
    total = len(corpus.posts) + len(corpus.comments)

    retained_ratio = retained / total if total > 0 else 0.0
    logger.info("filter_node_done", retained=retained, total=total, ratio=f"{retained_ratio:.2%}")

    filtered_corpus = FilteredCorpus(
        posts=filtered_posts,
        comments=filtered_comments,
        decisions=all_decisions,
        retained_ratio=retained_ratio,
    )

    return {**state, "filtered_corpus": filtered_corpus}
