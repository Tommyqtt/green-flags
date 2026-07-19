"""
Batch evaluation runner.

Reads eval dataset JSONL → runs each query through the agent pipeline →
collects metrics via LLM judge → writes results to SQLite.
"""

from __future__ import annotations

import json
import statistics
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from greenflags.agents.embedder import embedder_node
from greenflags.agents.filter import filter_node
from greenflags.agents.graph import build_graph, graph_invoke_config
from greenflags.agents.synthesizer import synthesizer_node
from greenflags.eval.judges import score_report
from greenflags.routing.research_entry import build_research_entry_components
from greenflags.schemas import (
    KeywordGroup,
    Platform,
    RawCorpus,
    SearchPlan,
)
from greenflags.tools.mcp_client import close_mcp_client

logger = structlog.get_logger(__name__)

DATASETS_DIR = Path(__file__).parent / "datasets"
FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_dataset(stem: str, query_ids: list[str] | None = None) -> list[dict]:
    path = DATASETS_DIR / f"{stem}.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"Dataset not found: {path}")

    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    if query_ids:
        items = [i for i in items if i["id"] in query_ids]

    return items


def load_corpus_fixtures(stem: str) -> dict[str, RawCorpus]:
    """Load cached corpus fixtures keyed by eval query id."""
    path = FIXTURES_DIR / f"{stem}.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"Corpus fixture not found: {path}")

    fixtures: dict[str, RawCorpus] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        query_id = row["query_id"]
        posts = row.get("posts", [])
        comments = row.get("comments", [])
        corpus_dict = {
            "posts": posts,
            "comments": comments,
            "fetch_metadata": row.get(
                "fetch_metadata",
                {
                    "total_posts": len(posts),
                    "total_comments": len(comments),
                    "platforms_queried": sorted({post["platform"] for post in posts}),
                    "fetch_duration_ms": 0.0,
                    "cache_hits": 1,
                },
            ),
        }
        fixtures[query_id] = RawCorpus.model_validate(corpus_dict)
    return fixtures


def _fixture_plan(item: dict[str, Any]) -> SearchPlan:
    topics = item.get("expected_topics", [])
    keyword_groups = [
        KeywordGroup(angle=topic, keywords=[f"{item['query']} {topic}"])
        for topic in topics[:5]
    ] or [KeywordGroup(angle=item["query"], keywords=[item["query"]])]

    return SearchPlan(
        refined_intent=f"基于缓存语料评估：{item['query']}",
        target_platforms=[Platform.XHS, Platform.ZHIHU],
        keyword_groups=keyword_groups,
        expected_post_count_per_platform=20,
        expected_depth="shallow",
        topic_entities=topics,
        pitfall_signals=["避雷", "踩坑", "翻车", "坑", "纠纷", "套路"],
    )


def summarize_results(
    rows: list[dict[str, Any]],
    *,
    stage: str,
    dataset: str,
    judge_model: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ok = [row for row in rows if "error" not in row]
    errors = [row for row in rows if "error" in row]

    def mean(key: str) -> float:
        return statistics.mean(row[key] for row in ok) if ok else 0.0

    return {
        "stage": stage,
        "dataset": dataset,
        "generated_at": datetime.now(UTC).isoformat(),
        "judge_model": judge_model,
        "config": config or {},
        "query_count": len(rows),
        "successful_count": len(ok),
        "error_count": len(errors),
        "mean_topic_coverage": mean("topic_coverage"),
        "mean_specificity": mean("specificity"),
        "mean_citation_density": mean("citation_density"),
        "mean_latency_ms": mean("latency_ms"),
        "reflection_trigger_rate": (
            sum(1 for row in ok if row.get("reflection_triggered")) / len(ok) if ok else 0.0
        ),
        "max_iteration_rate": (
            sum(1 for row in ok if row.get("max_iterations_reached")) / len(ok) if ok else 0.0
        ),
    }


async def run_dataset(dataset: str = "v1", query_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Run all queries in the dataset and return scored results."""
    items = load_dataset(dataset, query_ids)
    run_id = str(uuid.uuid4())
    results = []
    (
        _repository,
        _chat_grant_factory,
        explicit_grant_factory,
        research_facade,
    ) = build_research_entry_components()

    for item in items:
        logger.info("eval_query_start", query_id=item["id"])
        start = time.time()

        initial_state = {
            "user_query": item["query"],
            "session_id": f"eval:{item['id']}",
            "iteration": 0,
            "clarification_assessment": None,
            "current_plan": None,
            "plan_history": [],
            "raw_corpus": None,
            "filtered_corpus": None,
            "web_corpus": None,
            "report": None,
            "reflection": None,
            "should_loop": False,
            "trace_events": [],
        }

        research_command = None
        claimed = False
        try:
            session_id = initial_state["session_id"]
            explicit_grant = await explicit_grant_factory.issue(
                caller="eval",
                invocation_id=f"eval-{run_id}-{item['id']}",
                concrete_subject=item["query"],
                session_id=session_id,
                topic_id=f"eval-topic:{item['id']}",
                scope=f"eval:{dataset}",
            )
            research_command = await research_facade.prepare_explicit(explicit_grant)
            claim = await research_facade.claim(research_command)
            if not claim.claimed:
                raise RuntimeError(
                    f"research dispatch is {claim.dispatch.status.value}; duplicate refused"
                )
            claimed = True
            graph = build_graph(research_command)
            final_state = await graph.ainvoke(
                initial_state,
                graph_invoke_config(research_command),
            )
            await research_facade.mark_completed(research_command)
            claimed = False
            latency_ms = (time.time() - start) * 1000
            report = final_state.get("report")
            reflection = final_state.get("reflection")
            plan_history = final_state.get("plan_history") or []
            iterations = final_state.get("iteration", 0)

            scores = await score_report(
                query=item["query"],
                expected_topics=item.get("expected_topics", []),
                min_citations=item.get("min_citations", 1),
                report=report,
            )

            result = {
                "run_id": run_id,
                "query_id": item["id"],
                "query": item["query"],
                "latency_ms": latency_ms,
                "iterations": iterations,
                "plan_count": len(plan_history),
                "reflection_triggered": len(plan_history) > 1,
                "max_iterations_reached": bool(
                    reflection.max_iterations_reached if reflection is not None else False
                ),
                **scores,
            }
        except Exception as exc:
            if claimed and research_command is not None:
                await research_facade.mark_uncertain(research_command, str(exc))
            logger.error("eval_query_failed", query_id=item["id"], error=str(exc))
            result = {
                "run_id": run_id,
                "query_id": item["id"],
                "query": item["query"],
                "error": str(exc),
            }
        finally:
            await close_mcp_client()

        results.append(result)
        logger.info("eval_query_done", query_id=item["id"], result=result)

    return results


async def run_cached_dataset(
    dataset: str = "v1_ci",
    *,
    fixture: str | None = None,
    query_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Run eval from cached corpus fixtures without calling MCP/MediaCrawler."""
    items = load_dataset(dataset, query_ids)
    fixtures = load_corpus_fixtures(fixture or dataset)
    run_id = str(uuid.uuid4())
    results = []

    for item in items:
        logger.info("cached_eval_query_start", query_id=item["id"])
        start = time.time()
        plan = _fixture_plan(item)

        initial_state = {
            "user_query": item["query"],
            "session_id": f"cached-eval:{item['id']}",
            "iteration": 0,
            "clarification_assessment": None,
            "current_plan": plan,
            "plan_history": [plan],
            "raw_corpus": fixtures[item["id"]],
            "filtered_corpus": None,
            "web_corpus": None,
            "report": None,
            "reflection": None,
            "should_loop": False,
            "trace_events": [],
        }

        try:
            filtered_state = await filter_node(initial_state)
            embedded_state = await embedder_node(filtered_state)
            final_state = await synthesizer_node(embedded_state)
            latency_ms = (time.time() - start) * 1000
            report = final_state.get("report")

            scores = await score_report(
                query=item["query"],
                expected_topics=item.get("expected_topics", []),
                min_citations=item.get("min_citations", 1),
                report=report,
            )

            result = {
                "run_id": run_id,
                "query_id": item["id"],
                "query": item["query"],
                "latency_ms": latency_ms,
                "iterations": 1,
                "plan_count": 1,
                "reflection_triggered": False,
                "max_iterations_reached": False,
                "fixture": fixture or dataset,
                **scores,
            }
        except Exception as exc:
            logger.error("cached_eval_query_failed", query_id=item["id"], error=str(exc))
            result = {
                "run_id": run_id,
                "query_id": item["id"],
                "query": item["query"],
                "fixture": fixture or dataset,
                "error": str(exc),
            }

        results.append(result)
        logger.info("cached_eval_query_done", query_id=item["id"], result=result)

    return results
