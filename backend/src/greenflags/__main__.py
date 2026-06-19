"""
CLI entrypoint.

Usage:
    python -m greenflags ask "我想避雷办理日本签证"
    python -m greenflags serve
"""

import asyncio
import json
import logging
import os
import warnings
from pathlib import Path

import click
import structlog
import uvicorn
from rich.console import Console
from rich.markdown import Markdown

console = Console()
logger = structlog.get_logger(__name__)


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
@click.option(
    "--output-md",
    default=None,
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write the final Markdown report to this file",
)
@click.option(
    "--clarify",
    is_flag=True,
    default=False,
    help="Run the Clarifier first, prompt for missing context, then search.",
)
def ask(query: str, platforms: str, deep: bool, json_output: bool, output_md: Path | None, clarify: bool) -> None:
    """Run a single query and print the report to stdout."""
    asyncio.run(_ask(query, platforms, deep, json_output, output_md, clarify))


def _format_clarification_questions(assessment) -> str:
    question_lines = [
        f"- {question.question}（{question.why_it_matters}）"
        for question in assessment.clarification_questions
    ]
    if not question_lines:
        return "Clarifier thinks this query is specific enough."
    return "\n".join(question_lines)


def _prompt_for_clarification_answers(assessment) -> dict[str, str]:
    if not assessment.clarification_questions:
        return {}

    console.print(Markdown("## Clarifier 需要先确认的信息\n\n" + _format_clarification_questions(assessment)))
    answers: dict[str, str] = {}
    for question in assessment.clarification_questions:
        answer = click.prompt(
            f"{question.question}\n{question.why_it_matters}",
            default="",
            show_default=False,
        ).strip()
        if answer:
            answers[question.field] = answer
    return answers


def _build_enriched_query(query: str, answers: dict[str, str]) -> str:
    if not answers:
        return query

    answer_lines = "\n".join(f"- {field}: {answer}" for field, answer in answers.items())
    return f"{query}\n\nCLI 补充信息:\n{answer_lines}"


def _assessment_after_answers(assessment, answers: dict[str, str]):
    if not answers:
        return assessment

    remaining_questions = [
        question
        for question in assessment.clarification_questions
        if question.field not in answers
    ]
    assumed_scope = [*assessment.assumed_scope, "已根据 CLI 补充信息检索"]
    return assessment.model_copy(
        update={
            "is_specific_enough": not remaining_questions,
            "specificity_score": max(assessment.specificity_score, 0.75 if not remaining_questions else 0.55),
            "clarification_questions": remaining_questions,
            "assumed_scope": assumed_scope,
        }
    )


def _emit_markdown_report(markdown: str, output_md: Path | None) -> None:
    if output_md:
        output_md.parent.mkdir(parents=True, exist_ok=True)
        output_md.write_text(markdown, encoding="utf-8")
        console.print(f"[green]Markdown report written to:[/] {output_md}")
    else:
        console.print(Markdown(markdown))


def _write_audit_payload(
    payload: dict,
    *,
    query: str,
    platform_list: list[str],
    session_id: str,
    cache_hit: bool,
) -> dict:
    from greenflags.reporting import write_report_audit_files

    try:
        audited_payload = write_report_audit_files(
            payload,
            query=query,
            platforms=platform_list,
            session_id=session_id,
            cache_hit=cache_hit,
        )
    except Exception as exc:
        logger.warning("report_audit_write_failed", error=str(exc), session_id=session_id)
        console.print(f"[yellow]Warning: failed to write report audit file:[/] {exc}")
        return payload

    audit_path = audited_payload.get("audit", {}).get("markdown_path")
    if audit_path:
        console.print(f"[dim]Audit report stored at:[/] {audit_path}")
    return audited_payload


def _initial_state(
    *,
    query: str,
    session_id: str,
    platform_list: list[str],
    clarification_assessment=None,
) -> dict:
    return {
        "user_query": query,
        "session_id": session_id,
        "requested_platforms": platform_list,
        "iteration": 0,
        "clarification_assessment": clarification_assessment,
        "current_plan": None,
        "plan_history": [],
        "raw_corpus": None,
        "filtered_corpus": None,
        "report": None,
        "reflection": None,
        "should_loop": False,
        "trace_events": [],
    }


async def _ask(
    query: str,
    platforms: str,
    deep: bool,
    json_output: bool,
    output_md: Path | None,
    clarify: bool,
) -> None:
    _quiet_startup_loggers()

    import json as _json

    from greenflags.agents.clarifier import clarifier_node
    from greenflags.agents.graph import build_graph, graph_invoke_config
    from greenflags.config import get_settings
    from greenflags.reporting import report_payload_with_markdown
    from greenflags.storage.redis_client import close_redis, get_cached_report, set_cached_report
    from greenflags.tools.mcp_client import close_mcp_client

    get_settings()
    platform_list = sorted(p.strip() for p in platforms.split(",") if p.strip())

    console.print(f"[bold cyan]Query:[/] {query}")
    console.print(f"[dim]Platforms: {', '.join(platform_list)} | Deep: {deep}[/]\n")

    result: dict | None = None
    query_for_run = query
    clarification_assessment = None
    try:
        if clarify:
            clarifier_state = _initial_state(query=query, session_id="cli:clarifier", platform_list=platform_list)
            clarifier_result = await clarifier_node(clarifier_state)
            clarification_assessment = clarifier_result["clarification_assessment"]
            answers = _prompt_for_clarification_answers(clarification_assessment)
            query_for_run = _build_enriched_query(query, answers)
            clarification_assessment = _assessment_after_answers(clarification_assessment, answers)
            if answers:
                console.print(Markdown("## 已加入补充信息\n\n" + "\n".join(f"- {v}" for v in answers.values())))

        # ── Cache check ───────────────────────────────────────────────────────
        try:
            cached = await get_cached_report(query_for_run, platform_list)
        except Exception:
            cached = None

        if cached:
            console.print("[dim cyan]⚡ Cache hit — returning stored report.[/]\n")
            cached_payload = report_payload_with_markdown(cached)
            cached_payload = _write_audit_payload(
                cached_payload,
                query=query_for_run,
                platform_list=platform_list,
                session_id="cli",
                cache_hit=True,
            )
            if json_output:
                console.print_json(_json.dumps(cached_payload, ensure_ascii=False, indent=2))
                if output_md:
                    _emit_markdown_report(cached_payload["markdown"], output_md)
            else:
                _emit_markdown_report(cached_payload["markdown"], output_md)
            return

        # ── Full graph run ────────────────────────────────────────────────────
        graph = build_graph(include_clarifier=not clarify)
        session_id = "cli"

        initial_state = _initial_state(
            query=query_for_run,
            session_id=session_id,
            platform_list=platform_list,
            clarification_assessment=clarification_assessment,
        )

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
        report_dict = report_payload_with_markdown(report)
        report_dict = _write_audit_payload(
            report_dict,
            query=query_for_run,
            platform_list=platform_list,
            session_id="cli",
            cache_hit=False,
        )

        try:
            await set_cached_report(query_for_run, platform_list, report_dict)
        except Exception:
            pass  # Redis unavailable — still return the report

        if json_output:
            console.print_json(_json.dumps(report_dict, ensure_ascii=False, indent=2))
            if output_md:
                _emit_markdown_report(report_dict["markdown"], output_md)
        else:
            _emit_markdown_report(report_dict["markdown"], output_md)
    else:
        console.print("[red]No report generated.[/]")


@cli.command("clarify")
@click.argument("query")
@click.option("--json-output", is_flag=True, default=False, help="Output raw JSON assessment")
def clarify_cmd(query: str, json_output: bool) -> None:
    """Run only the Clarifier agent for a query."""
    asyncio.run(_clarify(query, json_output))


async def _clarify(query: str, json_output: bool) -> None:
    _quiet_startup_loggers()

    import json as _json

    from greenflags.agents.clarifier import clarifier_node

    state = _initial_state(query=query, session_id="cli:clarify", platform_list=[])
    result = await clarifier_node(state)
    assessment = result["clarification_assessment"]

    if json_output:
        console.print_json(_json.dumps(assessment.model_dump(mode="json"), ensure_ascii=False, indent=2))
        return

    status = "足够具体" if assessment.is_specific_enough else "需要补充信息"
    console.print(Markdown(f"# Clarifier 结果：{status}\n\nSpecificity: {assessment.specificity_score:.2f}"))
    if assessment.missing_dimensions:
        console.print(Markdown("## 缺少的维度\n\n" + "\n".join(f"- {item}" for item in assessment.missing_dimensions)))
    console.print(Markdown("## 建议追问\n\n" + _format_clarification_questions(assessment)))
    if assessment.search_implications:
        console.print(Markdown("## 对搜索策略的影响\n\n" + "\n".join(f"- {item}" for item in assessment.search_implications)))


@cli.command("eval")
@click.option("--dataset", default="v1_ci", show_default=True, help="Eval dataset stem")
@click.option(
    "--out",
    default="eval-results.json",
    show_default=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="Where to write the JSON artifact",
)
@click.option(
    "--cached-fixtures",
    default=None,
    help="Corpus fixture stem. When set, eval never calls MCP/MediaCrawler.",
)
def eval_cmd(dataset: str, out: Path, cached_fixtures: str | None) -> None:
    """Run an eval dataset and write a JSON artifact."""
    asyncio.run(_eval(dataset, out, cached_fixtures))


async def _eval(dataset: str, out: Path, cached_fixtures: str | None) -> None:
    _quiet_startup_loggers()

    from greenflags.config import get_settings
    from greenflags.eval.runner import run_cached_dataset, run_dataset, summarize_results

    settings = get_settings()
    if cached_fixtures:
        rows = await run_cached_dataset(dataset, fixture=cached_fixtures)
        stage = "phase3-cached-ci"
        config = {"cached_fixtures": cached_fixtures, "live_crawling": False}
    else:
        rows = await run_dataset(dataset)
        stage = "phase3-live"
        config = {"live_crawling": True}

    payload = {
        "summary": summarize_results(
            rows,
            stage=stage,
            dataset=dataset,
            judge_model=settings.llm_judge_model,
            config=config,
        ),
        "results": rows,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    console.print_json(json.dumps(payload["summary"], ensure_ascii=False, indent=2))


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
