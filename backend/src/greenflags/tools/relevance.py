"""
Lexical relevance scoring for pitfall-intent (避雷) retrieval.

Used by searcher pre-rank, filter heuristics, and hybrid rerank.
"""

from __future__ import annotations

import re

from greenflags.schemas import Comment, Post, SearchPlan

PITFALL_LEXICON: tuple[str, ...] = (
    "避雷",
    "踩坑",
    "翻车",
    "千万别",
    "后悔",
    "套路",
    "黑店",
    "被拒",
    "拒签",
    "坑爹",
    "坑",
    "骗局",
    "差评",
    "不推荐",
    "踩雷",
    "血泪",
)

NEGATIVE_HINTS: tuple[str, ...] = ("拒", "骗", "坑", "差", "烂", "坑人", "不要", "别去")


def topic_tokens_from_plan(plan: SearchPlan) -> list[str]:
    tokens: list[str] = []
    for entity in plan.topic_entities:
        if len(entity.strip()) >= 2:
            tokens.append(entity.strip())
    for group in plan.keyword_groups:
        if len(group.angle.strip()) >= 2:
            tokens.append(group.angle.strip())
        for kw in group.keywords:
            for part in _strip_pitfall_words(kw).split():
                if len(part) >= 2:
                    tokens.append(part)
    return list(dict.fromkeys(tokens))


def _strip_pitfall_words(text: str) -> str:
    cleaned = text
    for word in PITFALL_LEXICON:
        cleaned = cleaned.replace(word, " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def _plan_keywords(plan: SearchPlan) -> list[str]:
    keywords: list[str] = []
    for group in plan.keyword_groups:
        keywords.extend(group.keywords)
    return keywords


def is_pitfall_query(user_query: str, plan: SearchPlan | None) -> bool:
    text = user_query
    if plan:
        text += " " + plan.refined_intent + " " + " ".join(_plan_keywords(plan))
    return any(word in text for word in PITFALL_LEXICON)


def score_text(
    text: str,
    *,
    user_query: str,
    plan: SearchPlan | None = None,
) -> float:
    """Higher = more relevant to pitfall research intent."""
    if not text.strip():
        return 0.0

    score = 0.0
    tokens = topic_tokens_from_plan(plan) if plan else []
    if not tokens:
        for part in re.split(r"[,，\s]+", _strip_pitfall_words(user_query)):
            if len(part) >= 2:
                tokens.append(part)

    for token in tokens:
        if token in text:
            score += 3.0

    if plan:
        for kw in _plan_keywords(plan):
            if kw in text:
                score += 2.0
        if plan.refined_intent and any(chunk in text for chunk in plan.refined_intent.split("，")):
            score += 1.0
        for signal in plan.pitfall_signals:
            if signal in text:
                score += 2.0

    for word in PITFALL_LEXICON:
        if word in text:
            score += 1.5

    if is_pitfall_query(user_query, plan):
        if any(hint in text for hint in NEGATIVE_HINTS):
            score += 1.0

    return score


def score_post(post: Post, *, user_query: str, plan: SearchPlan | None = None) -> float:
    return score_text(f"{post.title} {post.content}", user_query=user_query, plan=plan)


def score_comment(comment: Comment, *, user_query: str, plan: SearchPlan | None = None) -> float:
    return score_text(comment.content, user_query=user_query, plan=plan)


def passes_heuristic_intent(
    text: str,
    *,
    user_query: str,
    plan: SearchPlan | None = None,
    min_score: float = 2.0,
) -> bool:
    """Cheap gate before LLM classification."""
    return score_text(text, user_query=user_query, plan=plan) >= min_score


def dedupe_posts(posts: list[Post]) -> list[Post]:
    seen: set[str] = set()
    unique: list[Post] = []
    for post in posts:
        key = f"{post.platform.value}:{post.post_id}"
        if key in seen:
            continue
        seen.add(key)
        unique.append(post)
    return unique


def dedupe_comments(comments: list[Comment]) -> list[Comment]:
    seen: set[str] = set()
    unique: list[Comment] = []
    for comment in comments:
        key = f"{comment.platform.value}:{comment.comment_id}"
        if key in seen:
            continue
        seen.add(key)
        unique.append(comment)
    return unique


def rank_posts(posts: list[Post], *, user_query: str, plan: SearchPlan | None, top_k: int | None = None) -> list[Post]:
    ranked = sorted(posts, key=lambda p: score_post(p, user_query=user_query, plan=plan), reverse=True)
    return ranked[:top_k] if top_k else ranked


def rank_comments(
    comments: list[Comment],
    *,
    user_query: str,
    plan: SearchPlan | None,
    top_k: int | None = None,
) -> list[Comment]:
    ranked = sorted(comments, key=lambda c: score_comment(c, user_query=user_query, plan=plan), reverse=True)
    return ranked[:top_k] if top_k else ranked


def default_pitfall_signals_from_plan(plan: SearchPlan) -> list[str]:
    """Derive pitfall signals from keyword groups when planner omits explicit list."""
    signals: list[str] = list(PITFALL_LEXICON[:8])
    for group in plan.keyword_groups:
        for kw in group.keywords:
            for word in PITFALL_LEXICON:
                if word in kw and word not in signals:
                    signals.append(word)
    return signals
