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

    def _sse(event_type: str, payload: dict) -> str:
        data = json.dumps({"type": event_type, "payload": payload}, ensure_ascii=False)
        return f"data: {data}\n\n"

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

    try:
        # Stream events from LangGraph
        async for event in graph.astream_events(initial_state, config, version="v2"):
            kind = event["event"]

            if kind == "on_chain_start":
                node = event.get("name", "")
                if node in ("planner", "searcher", "filter", "synthesizer", "reflector"):
                    yield _sse(TraceEventType.AGENT_START.value, {"name": node})

            elif kind == "on_chain_end":
                output = event.get("data", {}).get("output", {})
                # Forward any trace_events accumulated during node execution
                for trace_event in (output.get("trace_events") or []):
                    if hasattr(trace_event, "model_dump"):
                        te = trace_event.model_dump()
                    else:
                        te = trace_event
                    yield _sse(te["type"], te["payload"])

            elif kind == "on_chain_stream":
                # Token-level streaming (if model supports it)
                chunk = event.get("data", {}).get("chunk", "")
                if chunk:
                    yield _sse(TraceEventType.TOKEN.value, {"text": str(chunk)})

        # Emit final report
        final_state = await graph.ainvoke(initial_state, config)
        if final_state.get("report"):
            report = final_state["report"]
            yield _sse(
                TraceEventType.FINAL_REPORT.value,
                report.model_dump(mode="json"),
            )

    except Exception as exc:
        logger.error("chat_stream_error", error=str(exc), session_id=session_id)
        yield _sse(TraceEventType.ERROR.value, {"message": str(exc)})
    finally:
        await close_mcp_client()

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
