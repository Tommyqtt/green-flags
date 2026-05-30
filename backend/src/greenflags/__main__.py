"""
CLI entrypoint.

Usage:
    python -m greenflags ask "我想避雷办理日本签证"
    python -m greenflags serve
"""

import asyncio

import click
import uvicorn
from rich.console import Console
from rich.markdown import Markdown

console = Console()


@click.group()
def cli() -> None:
    """Green Flags Agent — Chinese UGC pitfall researcher."""


@cli.command()
@click.argument("query")
@click.option("--platforms", default="xhs,zhihu", show_default=True, help="Comma-separated platforms")
@click.option("--deep", is_flag=True, default=False, help="Deep mode (more posts, slower)")
@click.option("--json-output", is_flag=True, default=False, help="Output raw JSON report")
def ask(query: str, platforms: str, deep: bool, json_output: bool) -> None:
    """Run a single query and print the report to stdout."""
    asyncio.run(_ask(query, platforms, deep, json_output))


async def _ask(query: str, platforms: str, deep: bool, json_output: bool) -> None:
    from greenflags.agents.graph import build_graph
    from greenflags.config import get_settings

    get_settings()
    console.print(f"[bold cyan]Query:[/] {query}")
    console.print(f"[dim]Platforms: {platforms} | Deep: {deep}[/]\n")

    graph = build_graph()

    initial_state = {
        "user_query": query,
        "session_id": "cli",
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

    # TODO: implement streaming output — for now run synchronously
    result = await graph.ainvoke(initial_state)

    if result.get("report"):
        report = result["report"]
        if json_output:
            import json
            console.print_json(json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2))
        else:
            console.print(Markdown(f"# {report.title}\n\n{report.summary}"))
            for section in report.sections:
                console.print(Markdown(f"## {section.heading} [{section.risk_level.upper()}]\n\n{section.description}"))
    else:
        console.print("[red]No report generated.[/]")


@cli.command()
@click.option("--host", default="0.0.0.0", show_default=True)
@click.option("--port", default=8000, show_default=True)
@click.option("--reload", is_flag=True, default=False)
def serve(host: str, port: int, reload: bool) -> None:
    """Start the FastAPI server."""
    uvicorn.run(
        "greenflags.main:app",
        host=host,
        port=port,
        reload=reload,
        log_level="info",
    )


if __name__ == "__main__":
    cli()
