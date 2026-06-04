"""
POST /api/chat — SSE streaming chat endpoint.

Request body → runs the LangGraph pipeline → streams TraceEvents as SSE.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator

import structlog
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from greenflags.agents.graph import build_graph, graph_invoke_config
from greenflags.schemas import TraceEventType
from greenflags.storage.redis_client import close_redis, get_cached_report, set_cached_report
from greenflags.tools.mcp_client import close_mcp_client

logger = structlog.get_logger(__name__)
router = APIRouter()


class ChatOptions(BaseModel):
    platforms: list[str] = ["xhs", "zhihu"]
    max_iterations: int = 2
    deep_mode: bool = False


class ChatRequest(BaseModel):
    session_id: str = ""
    query: str
    options: ChatOptions = ChatOptions()


async def _stream_graph(request: ChatRequest) -> AsyncGenerator[str, None]:
    """Run the LangGraph pipeline and yield SSE-formatted events."""
    session_id = request.session_id or str(uuid.uuid4())
    platform_list = sorted(p.strip() for p in request.options.platforms if p.strip())

    def _sse(event_type: str, payload: dict) -> str:
        data = json.dumps({"type": event_type, "payload": payload}, ensure_ascii=False)
        return f"data: {data}\n\n"

    # ── Cache check ───────────────────────────────────────────────────────────
    try:
        cached = await get_cached_report(request.query, platform_list)
    except Exception:
        cached = None

    if cached:
        logger.info("chat_cache_hit", session_id=session_id, query=request.query)
        yield _sse(TraceEventType.CACHE_HIT.value, {"ttl_seconds": 86400})
        yield _sse(TraceEventType.FINAL_REPORT.value, cached)
        yield "data: [DONE]\n\n"
        await close_redis()
        return

    # ── Full graph run ────────────────────────────────────────────────────────
    yield _sse(TraceEventType.AGENT_START.value, {"name": "planner"})

    graph = build_graph()

    initial_state = {
        "user_query": request.query,
        "session_id": session_id,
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

    config = graph_invoke_config(session_id)
    report_dict: dict | None = None

    try:
        async for event in graph.astream_events(initial_state, config, version="v2"):
            kind = event["event"]

            if kind == "on_chain_start":
                node = event.get("name", "")
                if node in ("planner", "searcher", "filter", "synthesizer", "reflector"):
                    yield _sse(TraceEventType.AGENT_START.value, {"name": node})

            elif kind == "on_chain_end":
                output = event.get("data", {}).get("output", {})
                for trace_event in (output.get("trace_events") or []):
                    if hasattr(trace_event, "model_dump"):
                        te = trace_event.model_dump()
                    else:
                        te = trace_event
                    yield _sse(te["type"], te["payload"])

                # Capture report as it comes out of the synthesizer node
                if output.get("report") and report_dict is None:
                    report_obj = output["report"]
                    report_dict = report_obj.model_dump(mode="json") if hasattr(report_obj, "model_dump") else report_obj

            elif kind == "on_chain_stream":
                chunk = event.get("data", {}).get("chunk", "")
                if chunk:
                    yield _sse(TraceEventType.TOKEN.value, {"text": str(chunk)})

        if report_dict:
            yield _sse(TraceEventType.FINAL_REPORT.value, report_dict)
            try:
                await set_cached_report(request.query, platform_list, report_dict)
            except Exception:
                pass  # Redis unavailable — still return the report

    except Exception as exc:
        logger.error("chat_stream_error", error=str(exc), session_id=session_id)
        yield _sse(TraceEventType.ERROR.value, {"message": str(exc)})
    finally:
        await close_mcp_client()
        await close_redis()

    yield "data: [DONE]\n\n"


@router.post("/chat")
async def chat(request: ChatRequest) -> StreamingResponse:
    return StreamingResponse(
        _stream_graph(request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
