"""
Filter Agent Node.

Responsibility: Remove noise (ads, spam, low-quality, off-topic content)
before passing the corpus to the Synthesizer.

Approach:
1. Heuristic pre-filter (length, emoji ratio, link density, intent overlap) — free
2. LLM batch classifier (20 items per call) — cheap model
3. Lexical rerank of survivors before synthesis
"""

from __future__ import annotations

import json
import re

import structlog

from greenflags.agents.state import GraphState
from greenflags.config import get_settings
from greenflags.llm.factory import get_llm
from greenflags.llm.message_text import message_text
from greenflags.schemas import (
    FilterDecision,
    FilteredCorpus,
    SearchPlan,
    TraceEvent,
    TraceEventType,
)
from greenflags.tools.relevance import (
    default_pitfall_signals_from_plan,
    passes_heuristic_intent,
    rank_comments,
    rank_posts,
)

logger = structlog.get_logger(__name__)
settings = get_settings()

BATCH_SIZE = 20
MIN_POSTS_AFTER_FILTER = 4
VALID_CATEGORIES = {"valuable", "promotional", "spam", "off_topic", "low_quality"}
CATEGORY_ALIASES = {
    "valualbe": "valuable",
    "valueable": "valuable",
    "valuable_content": "valuable",
    "offtopic": "off_topic",
    "off-topic": "off_topic",
    "lowquality": "low_quality",
    "low-quality": "low_quality",
}

MAKING_INTENT_TERMS = ("做", "制作", "自制", "烘焙", "甜品", "蛋糕")
MAKING_PROCESS_TERMS = (
    "做",
    "自制",
    "配方",
    "比例",
    "步骤",
    "搅拌",
    "打发",
    "吉利丁",
    "奶油",
    "蛋白",
    "冷藏",
    "冷冻",
    "凝固",
    "淋面",
    "饼底",
    "奥利奥",
    "糊",
    "稀",
    "翻车",
)
PURCHASE_CONTEXT_TERMS = ("店", "探店", "餐厅", "brunch", "盒马", "买", "购买", "价格", "推荐这个")

FILTER_SYSTEM_PROMPT = """\
You are a content quality classifier for Chinese UGC posts and comments.
The user is researching "避雷" (pitfall avoidance): real negative experiences, warnings,
and actionable lessons — NOT generic guides, ads, or unrelated viral content.

Classify each item as:
- valuable: on-topic pitfall/warning experience with concrete details
- promotional: ads, agency marketing disguised as advice, contact-wechat spam
- spam: irrelevant links, bot-like repetition
- off_topic: wrong domain (e.g. haircut, shopping) or no connection to user intent
- low_quality: too vague, no actionable detail

Respond ONLY with a JSON array (no markdown fences), one object per item:
[
  { "item_id": "...", "category": "valuable|promotional|spam|off_topic|low_quality", "confidence": 0.0-1.0, "reason": "..." }
]
"""


def _strip_json_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
    return raw.strip()


def _heuristic_filter(content: str) -> bool:
    """Return True if item passes basic quality checks."""
    if len(content) < 10:
        return False
    link_count = len(re.findall(r"http[s]?://", content))
    if link_count > 2:
        return False
    emoji_count = len(re.findall(r"[\U00010000-\U0010ffff]", content))
    if len(content) > 0 and emoji_count / len(content) > 0.3:
        return False
    return True


def _build_intent_context(state: GraphState) -> str:
    plan = state.get("current_plan")
    lines = [f"User query: {state['user_query']}"]
    if plan:
        lines.append(f"Refined intent: {plan.refined_intent}")
        if plan.topic_entities:
            lines.append(f"Topic entities: {', '.join(plan.topic_entities)}")
        if plan.pitfall_signals:
            lines.append(f"Pitfall signals: {', '.join(plan.pitfall_signals)}")
        for group in plan.keyword_groups:
            lines.append(f"Angle [{group.angle}]: {', '.join(group.keywords)}")
    return "\n".join(lines)


def _ensure_plan_signals(plan: SearchPlan | None) -> SearchPlan | None:
    if plan is None:
        return None
    updates: dict = {}
    if not plan.pitfall_signals:
        updates["pitfall_signals"] = default_pitfall_signals_from_plan(plan)
    if not plan.topic_entities and plan.keyword_groups:
        entities = [group.angle for group in plan.keyword_groups if group.angle]
        updates["topic_entities"] = entities
    if updates:
        return plan.model_copy(update=updates)
    return plan


def _is_making_intent(state: GraphState) -> bool:
    plan = state.get("current_plan")
    text = state["user_query"]
    if plan:
        text += f" {plan.refined_intent} " + " ".join(plan.topic_entities)
    return any(term in text for term in MAKING_INTENT_TERMS)


def _matches_making_process(text: str) -> bool:
    has_process_signal = any(term in text for term in MAKING_PROCESS_TERMS)
    has_purchase_context = any(term.lower() in text.lower() for term in PURCHASE_CONTEXT_TERMS)
    # Purchase/restaurant reviews can mention the topic and "踩雷" but are weak evidence for how to make it.
    return has_process_signal and not (has_purchase_context and "第一次做" not in text and "自制" not in text)


async def _classify_batch(llm, items: list[dict], intent_context: str) -> list[FilterDecision]:
    """Run LLM classification on a batch of items."""
    prompt_items = json.dumps(items, ensure_ascii=False)
    user_msg = f"{intent_context}\n\nClassify these {len(items)} items:\n{prompt_items}"

    response = await llm.ainvoke([
        {"role": "system", "content": FILTER_SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ])
    raw = message_text(response)
    raw = _strip_json_fences(raw)

    decisions = []
    for d in json.loads(raw, strict=False):
        if isinstance(d, dict) and "category" not in d and "label" in d:
            d = {**d, "category": d["label"]}
        if isinstance(d, dict) and "category" in d:
            category = str(d["category"]).strip().lower()
            d = {**d, "category": CATEGORY_ALIASES.get(category, category)}
            if d["category"] not in VALID_CATEGORIES:
                logger.warning("filter_category_unknown", item_id=d.get("item_id", "unknown"), category=d["category"])
                d = {**d, "category": "low_quality", "reason": d.get("reason") or "unknown classifier category"}
        try:
            decisions.append(FilterDecision(**d))
        except Exception as exc:
            item_id = d.get("item_id", "unknown") if isinstance(d, dict) else "unknown"
            logger.warning("filter_decision_invalid", item_id=item_id, error=str(exc))
            decisions.append(
                FilterDecision(
                    item_id=item_id,
                    category="low_quality",
                    confidence=0.5,
                    reason="invalid classifier category",
                )
            )
    return decisions


async def filter_node(state: GraphState) -> GraphState:
    """Heuristic + LLM filter of raw corpus, then relevance rerank."""
    corpus = state["raw_corpus"]
    if corpus is None:
        raise ValueError("filter_node called without raw_corpus")

    plan = _ensure_plan_signals(state.get("current_plan"))
    user_query = state["user_query"]
    intent_context = _build_intent_context({**state, "current_plan": plan})
    making_intent = _is_making_intent({**state, "current_plan": plan})

    llm = get_llm(settings.llm_filter_model)

    all_items: list[dict] = []
    auto_reject: list[FilterDecision] = []
    quality_post_ids: set[str] = set()

    for post in corpus.posts:
        text = f"{post.title} {post.content}".strip()
        item_id = f"post:{post.post_id}"
        if making_intent and not _matches_making_process(text):
            auto_reject.append(
                FilterDecision(
                    item_id=item_id,
                    category="off_topic",
                    confidence=0.85,
                    reason="purchase/restaurant review is weak evidence for a making-process query",
                )
            )
            continue
        if not _heuristic_filter(text):
            auto_reject.append(
                FilterDecision(item_id=item_id, category="low_quality", confidence=0.9, reason="heuristic quality gate")
            )
            continue
        quality_post_ids.add(item_id)
        if not passes_heuristic_intent(text, user_query=user_query, plan=plan):
            auto_reject.append(
                FilterDecision(item_id=item_id, category="off_topic", confidence=0.85, reason="intent overlap gate")
            )
            continue
        all_items.append({"item_id": item_id, "title": post.title[:120], "content": post.content[:500]})

    for comment in corpus.comments:
        if not _heuristic_filter(comment.content):
            auto_reject.append(
                FilterDecision(
                    item_id=f"comment:{comment.comment_id}",
                    category="low_quality",
                    confidence=0.9,
                    reason="heuristic quality gate",
                )
            )
            continue
        if not passes_heuristic_intent(comment.content, user_query=user_query, plan=plan, min_score=1.5):
            auto_reject.append(
                FilterDecision(
                    item_id=f"comment:{comment.comment_id}",
                    category="off_topic",
                    confidence=0.8,
                    reason="intent overlap gate",
                )
            )
            continue
        all_items.append({
            "item_id": f"comment:{comment.comment_id}",
            "content": comment.content[:300],
        })

    all_decisions: list[FilterDecision] = list(auto_reject)
    for i in range(0, len(all_items), BATCH_SIZE):
        batch = all_items[i : i + BATCH_SIZE]
        try:
            decisions = await _classify_batch(llm, batch, intent_context)
            all_decisions.extend(decisions)
            decided_ids = {decision.item_id for decision in decisions}
            for item in batch:
                if item["item_id"] not in decided_ids:
                    all_decisions.append(
                        FilterDecision(
                            item_id=item["item_id"],
                            category="low_quality",
                            confidence=0.6,
                            reason="classifier omitted item",
                        )
                    )
        except Exception as exc:
            logger.warning("filter_batch_failed", batch_start=i, error=str(exc))
            for item in batch:
                all_decisions.append(
                    FilterDecision(item_id=item["item_id"], category="valuable", confidence=0.5, reason="classifier error")
                )

    valuable_ids = {d.item_id for d in all_decisions if d.category == "valuable"}
    omitted_item_ids = {d.item_id for d in all_decisions if d.reason == "classifier omitted item"}

    filtered_posts = [p for p in corpus.posts if f"post:{p.post_id}" in valuable_ids]
    if len(filtered_posts) < MIN_POSTS_AFTER_FILTER and quality_post_ids:
        backfill_needed = MIN_POSTS_AFTER_FILTER - len(filtered_posts)
        backfill_pool = [
            post
            for post in corpus.posts
            if f"post:{post.post_id}" in quality_post_ids
            and f"post:{post.post_id}" not in valuable_ids
            and f"post:{post.post_id}" not in omitted_item_ids
        ]
        backfill_posts = rank_posts(backfill_pool, user_query=user_query, plan=plan, top_k=backfill_needed)
        for post in backfill_posts:
            item_id = f"post:{post.post_id}"
            valuable_ids.add(item_id)
            all_decisions.append(
                FilterDecision(
                    item_id=item_id,
                    category="valuable",
                    confidence=0.45,
                    reason="coverage safety floor",
                )
            )
        filtered_posts = [p for p in corpus.posts if f"post:{p.post_id}" in valuable_ids]

    filtered_comments = [c for c in corpus.comments if f"comment:{c.comment_id}" in valuable_ids]

    ranked_posts = rank_posts(filtered_posts, user_query=user_query, plan=plan, top_k=40)
    ranked_comments = rank_comments(filtered_comments, user_query=user_query, plan=plan, top_k=100)

    retained = len(ranked_posts) + len(ranked_comments)
    total = len(corpus.posts) + len(corpus.comments)
    retained_ratio = retained / total if total > 0 else 0.0

    logger.info(
        "filter_node_done",
        retained=retained,
        total=total,
        ratio=f"{retained_ratio:.2%}",
        auto_rejected=len(auto_reject),
        safety_backfilled=sum(1 for d in all_decisions if d.reason == "coverage safety floor"),
    )

    trace_event = TraceEvent(
        type=TraceEventType.TOOL_RESULT,
        payload={"filtered_posts": len(ranked_posts), "filtered_comments": len(ranked_comments)},
    )

    filtered_corpus = FilteredCorpus(
        posts=ranked_posts,
        comments=ranked_comments,
        decisions=all_decisions,
        retained_ratio=retained_ratio,
    )

    return {
        **state,
        "current_plan": plan or state.get("current_plan"),
        "filtered_corpus": filtered_corpus,
        "trace_events": state["trace_events"] + [trace_event],
    }
