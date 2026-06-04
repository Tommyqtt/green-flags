"""
CLI entrypoint.

Usage:
    python -m greenflags ask "我想避雷办理日本签证"
    python -m greenflags serve
"""

import asyncio
import logging
import os
import warnings

import click
import uvicorn
from rich.console import Console
from rich.markdown import Markdown

console = Console()


def _quiet_startup_loggers() -> None:
    """Keep optional provider preload warnings out of the CLI output."""
    os.environ.setdefault("LITELLM_LOG", "ERROR")
    logging.getLogger("LiteLLM").setLevel(logging.ERROR)
    logging.getLogger("litellm").setLevel(logging.ERROR)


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
    _quiet_startup_loggers()

    import json as _json

    from greenflags.agents.graph import build_graph, graph_invoke_config
    from greenflags.config import get_settings
    from greenflags.storage.redis_client import close_redis, get_cached_report, set_cached_report
    from greenflags.tools.mcp_client import close_mcp_client

    get_settings()
    platform_list = sorted(p.strip() for p in platforms.split(",") if p.strip())

    console.print(f"[bold cyan]Query:[/] {query}")
    console.print(f"[dim]Platforms: {', '.join(platform_list)} | Deep: {deep}[/]\n")

    result: dict | None = None
    try:
        # ── Cache check ───────────────────────────────────────────────────────
        try:
            cached = await get_cached_report(query, platform_list)
        except Exception:
            cached = None

        if cached:
            console.print("[dim cyan]⚡ Cache hit — returning stored report.[/]\n")
            if json_output:
                console.print_json(_json.dumps(cached, ensure_ascii=False, indent=2))
            else:
                console.print(Markdown(f"# {cached.get('title', '')}\n\n{cached.get('summary', '')}"))
                for section in cached.get("sections", []):
                    console.print(
                        Markdown(
                            f"## {section.get('heading', '')} [{section.get('risk_level', '').upper()}]\n\n"
                            f"{section.get('description', '')}"
                        )
                    )
            return

        # ── Full graph run ────────────────────────────────────────────────────
        graph = build_graph()
        session_id = "cli"

        initial_state = {
            "user_query": query,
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

        with warnings.catch_warnings(record=True) as caught_warnings:
            warnings.simplefilter("always")
            result = await graph.ainvoke(initial_state, graph_invoke_config(session_id))
        for warning in caught_warnings:
            message = str(warning.message)
            if "Pydantic serializer warnings" in message:
                continue
            warnings.warn_explicit(
                warning.message,
                warning.category,
                warning.filename,
                warning.lineno,
            )
    finally:
        await close_mcp_client()
        await close_redis()

    if result and result.get("report"):
        report = result["report"]
        report_dict = report.model_dump(mode="json")

        try:
            await set_cached_report(query, platform_list, report_dict)
        except Exception:
            pass  # Redis unavailable — still return the report

        if json_output:
            console.print_json(_json.dumps(report_dict, ensure_ascii=False, indent=2))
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
