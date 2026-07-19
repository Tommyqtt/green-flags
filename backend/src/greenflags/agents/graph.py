"""
LangGraph DAG definition.

Default topology:
    clarifier → planner → searcher → web_searcher → filter → embedder → synthesizer → reflector
                                                                                         │
                ◄────────────────────────────────────────────────────────────────────────┘ (if should_loop)
                                                                                         │
                                                                                        END
"""

from __future__ import annotations

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from greenflags.agents.clarifier import clarifier_node
from greenflags.agents.embedder import embedder_node
from greenflags.agents.filter import filter_node
from greenflags.agents.planner import planner_node
from greenflags.agents.reflector import reflector_node
from greenflags.agents.searcher import searcher_node
from greenflags.agents.state import GraphState
from greenflags.agents.synthesizer import synthesizer_node
from greenflags.agents.web_searcher import web_searcher_node
from greenflags.routing.research_entry import (
    AuthorizedResearchCommand,
    require_authorized_command,
)


def graph_invoke_config(command: AuthorizedResearchCommand) -> dict:
    """LangGraph checkpointer requires a thread_id in configurable."""
    require_authorized_command(command)
    return {"configurable": {"thread_id": f"research:{command.run_id}"}}


def _route_after_reflector(state: GraphState) -> str:
    """Conditional edge: loop back to planner or finish."""
    return "planner" if state["should_loop"] else END


def build_graph(
    command: AuthorizedResearchCommand,
    *,
    include_clarifier: bool = True,
) -> StateGraph:
    """Build and compile the LangGraph application."""
    require_authorized_command(command)
    graph = StateGraph(GraphState)

    if include_clarifier:
        graph.add_node("clarifier", clarifier_node)
    graph.add_node("planner", planner_node)
    graph.add_node("searcher", searcher_node)
    graph.add_node("web_searcher", web_searcher_node)
    graph.add_node("filter", filter_node)
    graph.add_node("embedder", embedder_node)
    graph.add_node("synthesizer", synthesizer_node)
    graph.add_node("reflector", reflector_node)

    if include_clarifier:
        graph.set_entry_point("clarifier")
        graph.add_edge("clarifier", "planner")
    else:
        graph.set_entry_point("planner")
    graph.add_edge("planner", "searcher")
    graph.add_edge("searcher", "web_searcher")
    graph.add_edge("web_searcher", "filter")
    graph.add_edge("filter", "embedder")
    graph.add_edge("embedder", "synthesizer")
    graph.add_edge("synthesizer", "reflector")

    graph.add_conditional_edges(
        "reflector",
        _route_after_reflector,
        {"planner": "planner", END: END},
    )

    return graph.compile(checkpointer=MemorySaver())
