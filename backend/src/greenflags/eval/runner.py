"""
Batch evaluation runner.

Reads eval dataset JSONL → runs each query through the agent pipeline →
collects metrics via LLM judge → writes results to SQLite.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

import structlog

from greenflags.agents.graph import build_graph, graph_invoke_config
from greenflags.eval.judges import score_report
from greenflags.tools.mcp_client import close_mcp_client

logger = structlog.get_logger(__name__)

DATASETS_DIR = Path(__file__).parent / "datasets"


def load_dataset(stem: str, query_ids: list[str] | None = None) -> list[dict]:
    path = DATASETS_DIR / f"{stem}.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"Dataset not found: {path}")

    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    if query_ids:
        items = [i for i in items if i["id"] in query_ids]

    return items


async def run_dataset(dataset: str = "v1", query_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Run all queries in the dataset and return scored results."""
    items = load_dataset(dataset, query_ids)
    graph = build_graph()
    run_id = str(uuid.uuid4())
    results = []

    for item in items:
        logger.info("eval_query_start", query_id=item["id"])
        start = time.time()

        initial_state = {
            "user_query": item["query"],
            "session_id": f"eval:{item['id']}",
            "iteration": 0,
            "current_plan": None,
            "plan_history": [],
            "raw_corpus": None,
            "filtered_corpus": None,
            "report": None,
            "reflection": None,
            "should_loop": False,
            "trace_events": [],
        }

        try:
            session_id = initial_state["session_id"]
            final_state = await graph.ainvoke(initial_state, graph_invoke_config(session_id))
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
