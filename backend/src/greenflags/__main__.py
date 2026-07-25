"""
CLI entrypoint.

Usage:
    python -m greenflags ask "我想避雷办理日本签证"
    python -m greenflags serve
"""

import asyncio
import gc
import json
import logging
import os
import uuid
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


async def _settle_async_transports() -> None:
    """Let async stdio/network transports close before asyncio.run tears down."""
    await asyncio.sleep(0.1)
    gc.collect()
    await asyncio.sleep(0)


def _run_cli_async(coro):
    """Run CLI coroutine and collect transport cycles before loop close."""
    _patch_stream_writer_finalizer()
    _patch_subprocess_transport_finalizer()
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro)
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.run_until_complete(loop.shutdown_default_executor())
            gc.collect()
            loop.run_until_complete(asyncio.sleep(0))
        finally:
            asyncio.set_event_loop(None)
            loop.close()


def _patch_stream_writer_finalizer() -> None:
    """Suppress noisy StreamWriter finalizers after CLI loop shutdown.

    MCP stdio transports can leave a StreamWriter object to be finalized after
    its event loop has already closed. The operation is already over by then,
    so calling close() from __del__ can only print an ignored traceback.
    """

    writer_cls = asyncio.StreamWriter
    if getattr(writer_cls, "_greenflags_safe_del", False):
        return
    original_del = writer_cls.__del__

    def safe_del(self):
        loop = getattr(self, "_loop", None)
        if loop is not None and loop.is_closed():
            return
        try:
            original_del(self)
        except RuntimeError as exc:
            if "Event loop is closed" not in str(exc):
                raise

    writer_cls.__del__ = safe_del
    writer_cls._greenflags_safe_del = True


def _patch_subprocess_transport_finalizer() -> None:
    """Suppress noisy MCP stdio subprocess finalizers after CLI loop shutdown."""

    transport_cls = asyncio.base_subprocess.BaseSubprocessTransport
    if getattr(transport_cls, "_greenflags_safe_del", False):
        return
    original_del = transport_cls.__del__

    def safe_del(self):
        loop = getattr(self, "_loop", None)
        if loop is not None and loop.is_closed():
            return
        try:
            original_del(self)
        except RuntimeError as exc:
            if "Event loop is closed" not in str(exc):
                raise

    transport_cls.__del__ = safe_del
    transport_cls._greenflags_safe_del = True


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
@click.option(
    "--skip-auth-check",
    is_flag=True,
    default=False,
    help="Skip active platform login probes. Intended only for offline/debug runs.",
)
def ask(
    query: str,
    platforms: str,
    deep: bool,
    json_output: bool,
    output_md: Path | None,
    clarify: bool,
    skip_auth_check: bool,
) -> None:
    """Run a single query and print the report to stdout."""
    _run_cli_async(_ask(query, platforms, deep, json_output, output_md, clarify, skip_auth_check))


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
        "web_corpus": None,
        "report": None,
        "reflection": None,
        "should_loop": False,
        "trace_events": [],
    }


async def _ensure_cli_platform_auth(platforms: list[str]) -> None:
    """Probe requested platforms with hybrid readiness and recover via QR when needed."""
    from greenflags.auth import (
        AUTH_REQUIRED_STATUSES,
        AUTHENTICATED,
        check_platform_readiness,
        login_platform_qrcode,
        read_effective_platform_cookie,
    )
    from greenflags.storage.research_workspace import ResearchWorkspaceStore

    workspace = ResearchWorkspaceStore()
    await workspace.init()
    effective_cookies = {platform: read_effective_platform_cookie(platform) for platform in platforms}
    results = await check_platform_readiness(
        platforms,
        workspace=workspace,
        effective_cookies=effective_cookies,
        force_active_preflight=True,
    )
    for result in results:
        platform = result["platform"]
        status = result.get("status")
        decision = result.get("decision")
        if status == AUTHENTICATED or decision == "allow":
            console.print(f"[green]Authenticated:[/] {platform}")
            continue
        if status == "stub":
            console.print(f"[yellow]Skipping {platform}:[/] crawler is not implemented.")
            continue
        if decision == "block_ambiguous" or status in {"probe_failed", "busy"}:
            raise click.ClickException(
                f"Could not validate {platform} login: {result.get('message', status)}"
            )
        if status not in AUTH_REQUIRED_STATUSES and decision != "require_login":
            raise click.ClickException(f"Unexpected {platform} authentication status: {status}")

        reason = "expired" if status == "expired" else "missing"
        if not click.confirm(f"{platform} login is {reason}. Open a QR login window now?", default=True):
            raise click.ClickException(
                f"Authentication is required for {platform}. Remove it from --platforms or run `greenflags auth login {platform}`."
            )

        console.print(f"[cyan]Waiting for {platform} QR login...[/]")
        login_result = await login_platform_qrcode(platform, workspace=workspace)
        if login_result.get("status") != AUTHENTICATED:
            raise click.ClickException(
                f"{platform} QR login failed: {login_result.get('message', 'session was not validated')}"
            )
        console.print(f"[green]Login confirmed:[/] {platform}. Resuming the requested crawl.")


async def _ask(
    query: str,
    platforms: str,
    deep: bool,
    json_output: bool,
    output_md: Path | None,
    clarify: bool,
    skip_auth_check: bool,
) -> None:
    _quiet_startup_loggers()

    import json as _json

    from greenflags.agents.clarifier import clarifier_node
    from greenflags.agents.graph import build_graph, graph_invoke_config
    from greenflags.config import get_settings
    from greenflags.reporting import report_payload_with_markdown
    from greenflags.routing.research_entry import build_research_entry_components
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
            cached = await get_cached_report(
                query=query_for_run,
                platforms=platform_list,
                session_id="cli",
                topic_id="cli:topic",
                subject=query_for_run,
                router_version="explicit-cli-v1",
            )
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

        if not skip_auth_check:
            console.print("[bold]Checking platform login state...[/]")
            await _ensure_cli_platform_auth(platform_list)
            # Auth probes use the MCP singleton outside LangGraph. Close it before
            # graph execution so searcher opens/closes its MCP cancel scopes in one task.
            await close_mcp_client()
            console.print()

        # ── Full graph run ────────────────────────────────────────────────────
        session_id = "cli"
        (
            _repository,
            _chat_grant_factory,
            explicit_grant_factory,
            research_facade,
        ) = build_research_entry_components()
        explicit_grant = await explicit_grant_factory.issue(
            caller="cli",
            invocation_id=f"cli-{uuid.uuid4()}",
            concrete_subject=query_for_run,
            session_id=session_id,
            topic_id="cli:topic",
            scope="cli:ask",
        )
        research_command = await research_facade.prepare_explicit(explicit_grant)
        claim = await research_facade.claim(research_command)
        if not claim.claimed:
            raise click.ClickException(
                f"research dispatch is {claim.dispatch.status.value}; refusing duplicate execution"
            )
        graph = build_graph(research_command)

        initial_state = _initial_state(
            query=query_for_run,
            session_id=session_id,
            platform_list=platform_list,
            clarification_assessment=clarification_assessment,
        )

        try:
            with warnings.catch_warnings(record=True) as caught_warnings:
                warnings.simplefilter("always")
                result = await graph.ainvoke(
                    initial_state,
                    graph_invoke_config(research_command),
                )
            await research_facade.mark_completed(research_command)
        except BaseException as exc:
            await research_facade.mark_uncertain(research_command, str(exc))
            raise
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
        await _settle_async_transports()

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
            await set_cached_report(
                query=query_for_run,
                platforms=platform_list,
                session_id="cli",
                topic_id="cli:topic",
                subject=query_for_run,
                router_version="explicit-cli-v1",
                report=report_dict,
            )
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


@cli.group("auth")
def auth_group() -> None:
    """Inspect and refresh MediaCrawler platform logins."""


@auth_group.command("status")
@click.option("--platforms", default="xhs,zhihu,tieba,weibo", show_default=True)
@click.option("--active/--configured-only", default=True, help="Actively validate sessions with each platform.")
@click.option("--json-output", is_flag=True, default=False)
def auth_status_cmd(platforms: str, active: bool, json_output: bool) -> None:
    """Show login status for selected platforms."""
    _run_cli_async(_auth_status(platforms, active, json_output))


async def _auth_status(platforms: str, active: bool, json_output: bool) -> None:
    from greenflags.auth import check_platform_auth
    from greenflags.tools.mcp_client import close_mcp_client

    platform_list = [platform.strip() for platform in platforms.split(",") if platform.strip()]
    try:
        results = await check_platform_auth(platform_list, active=active)
    finally:
        await close_mcp_client()

    if json_output:
        console.print_json(json.dumps(results, ensure_ascii=False, indent=2))
        return
    for result in results:
        status = result.get("status", "unknown")
        color = "green" if status == "authenticated" else "yellow" if status in {"configured", "stub"} else "red"
        console.print(
            f"[{color}]{result['platform']}: {status}[/] "
            f"({result.get('credential_source', 'none')}) {result.get('message', '')}"
        )


@auth_group.command("login")
@click.argument("platform", type=click.Choice(["xhs", "zhihu", "tieba", "weibo"]))
def auth_login_cmd(platform: str) -> None:
    """Open a QR window and refresh one platform login."""
    _run_cli_async(_auth_login(platform))


async def _auth_login(platform: str) -> None:
    from greenflags.auth import login_platform_qrcode
    from greenflags.tools.mcp_client import close_mcp_client

    console.print(f"[cyan]Opening {platform} QR login...[/]")
    try:
        result = await login_platform_qrcode(platform)
    finally:
        await close_mcp_client()
    if result.get("status") != "authenticated":
        raise click.ClickException(result.get("message", f"{platform} login failed"))
    console.print(f"[green]{platform} login is authenticated.[/]")


@cli.command("clarify")
@click.argument("query")
@click.option("--json-output", is_flag=True, default=False, help="Output raw JSON assessment")
def clarify_cmd(query: str, json_output: bool) -> None:
    """Run only the Clarifier agent for a query."""
    _run_cli_async(_clarify(query, json_output))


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
    _run_cli_async(_eval(dataset, out, cached_fixtures))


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


@cli.command("eval-webrag-evidence")
@click.option("--dataset", default="web_impact_v1", show_default=True, help="Eval dataset stem")
@click.option(
    "--fixture",
    default=None,
    help="Fixture stem. Defaults to the dataset stem.",
)
@click.option(
    "--out",
    default="webrag-evidence-results.json",
    show_default=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="Where to write the JSON artifact",
)
def eval_webrag_evidence_cmd(dataset: str, fixture: str | None, out: Path) -> None:
    """Measure deterministic topic-coverage lift from cached web evidence."""
    from greenflags.eval.web_evidence import compare_web_evidence_coverage

    result = compare_web_evidence_coverage(dataset=dataset, fixture=fixture)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        key: result[key]
        for key in (
            "stage",
            "dataset",
            "fixture",
            "query_count",
            "mean_ugc_coverage",
            "mean_combined_coverage",
            "mean_coverage_delta",
            "improved_query_count",
        )
    }
    console.print_json(json.dumps(summary, ensure_ascii=False, indent=2))
    console.print(f"[green]WebRAG evidence artifact written to:[/] {out}")


@cli.command("eval-webrag-answer")
@click.option("--dataset", default="web_impact_v1", show_default=True, help="Eval dataset stem")
@click.option(
    "--fixture",
    default=None,
    help="Fixture stem. Defaults to the dataset stem.",
)
@click.option(
    "--out",
    default="webrag-answer-results.json",
    show_default=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="Where to write the JSON artifact",
)
def eval_webrag_answer_cmd(dataset: str, fixture: str | None, out: Path) -> None:
    """Measure deterministic answer-coverage lift from cached web evidence."""
    from greenflags.eval.web_evidence import compare_web_answer_coverage

    result = compare_web_answer_coverage(dataset=dataset, fixture=fixture)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        key: result[key]
        for key in (
            "stage",
            "dataset",
            "fixture",
            "query_count",
            "mean_ugc_answer_coverage",
            "mean_combined_answer_coverage",
            "mean_answer_coverage_delta",
            "improved_query_count",
        )
    }
    console.print_json(json.dumps(summary, ensure_ascii=False, indent=2))
    console.print(f"[green]WebRAG answer artifact written to:[/] {out}")


@cli.command("web-search")
@click.argument("query")
@click.option("--limit", default=3, show_default=True, help="Max web documents to display")
@click.option("--json-output", is_flag=True, default=False, help="Output raw JSON WebCorpus")
def web_search_cmd(query: str, limit: int, json_output: bool) -> None:
    """Run only the Web Searcher node for a query."""
    _run_cli_async(_web_search(query, limit, json_output))


async def _web_search(query: str, limit: int, json_output: bool) -> None:
    _quiet_startup_loggers()

    import json as _json

    from greenflags.agents.web_searcher import web_searcher_node
    from greenflags.schemas import KeywordGroup, Platform, SearchPlan

    plan = SearchPlan(
        refined_intent=f"通用网页检索：{query}",
        target_platforms=[Platform.XHS],
        keyword_groups=[KeywordGroup(angle="web", keywords=[query])],
        needs_web_search=True,
        web_queries=[query],
        web_search_goal="manual CLI web_searcher smoke test",
    )
    state = _initial_state(query=query, session_id="cli:web-search", platform_list=[])
    state["current_plan"] = plan
    state["plan_history"] = [plan]

    result = await web_searcher_node(state)
    corpus = result["web_corpus"]
    documents = corpus.documents[:limit]

    if json_output:
        console.print_json(_json.dumps(corpus.model_dump(mode="json"), ensure_ascii=False, indent=2))
        return

    console.print(Markdown(f"# Web Search Results\n\nDocuments: {len(corpus.documents)}"))
    for index, doc in enumerate(documents, start=1):
        console.print(
            Markdown(
                f"## {index}. {doc.title}\n\n"
                f"- Source: `{doc.source_name}` / `{doc.source_type.value}` / trust={doc.trust_score:.2f}\n"
                f"- URL: {doc.url}\n\n"
                f"{doc.snippet or doc.content[:240]}"
            )
        )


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
