"""Application settings loaded from environment variables / .env file."""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/src/greenflags/config.py → repo root
_REPO_ROOT = Path(__file__).resolve().parents[3]


class AppEnv(StrEnum):
    DEVELOPMENT = "development"
    DEMO = "demo"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── App ────────────────────────────────────────────────────────────────────
    app_env: AppEnv = AppEnv.DEVELOPMENT
    app_log_level: str = "INFO"
    app_host: str = "0.0.0.0"
    app_port: int = 8000

    # ── LLM providers ─────────────────────────────────────────────────────────
    deepseek_api_key: str = Field(default="", alias="DEEPSEEK_API_KEY")
    qwen_api_key: str = Field(default="", alias="QWEN_API_KEY")
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")

    # ── LLM model routing ──────────────────────────────────────────────────────
    llm_clarifier_model: str = "deepseek/deepseek-v4-flash"
    llm_planner_model: str = "deepseek/deepseek-v4-flash"
    llm_filter_model: str = "deepseek/deepseek-v4-flash"
    # Swap to "anthropic/claude-3-5-sonnet-20241022" for demos
    llm_synthesizer_model: str = "deepseek/deepseek-v4-flash"
    llm_reflector_model: str = "deepseek/deepseek-v4-flash"
    llm_judge_model: str = "openai/gpt-4o"

    # ── LangSmith ─────────────────────────────────────────────────────────────
    langsmith_api_key: str = ""
    langsmith_project: str = "green-flags"
    langsmith_tracing: bool = True

    # ── Storage ───────────────────────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379"
    qdrant_url: str = "http://localhost:6333"
    sqlite_path: str = "./data/greenflags.db"
    report_audit_dir: str = "./data/reports"
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_vector_size: int = 512

    # ── MCP ───────────────────────────────────────────────────────────────────
    mcp_server_path: str = "./mcp-server"
    mcp_transport: str = "stdio"  # stdio | sse
    mcp_server_url: str = "http://localhost:8001"  # used when mcp_transport=sse

    # ── MediaCrawler cookies (populated via docs/mediacrawler-setup.md) ───────
    mediacrawler_headless: bool = False
    mediacrawler_user_data_dir: str = "./data/playwright"
    mediacrawler_xhs_cookie: str = ""
    mediacrawler_zhihu_cookie: str = ""
    mediacrawler_tieba_cookie: str = ""
    mediacrawler_weibo_cookie: str = ""
    # 0 = batch all planner keywords in one browser run; 1 = debug with a single keyword
    mediacrawler_max_keywords_per_run: int = 0
    # 0 = trust the planner; positive values cap each keyword's crawl/readback budget
    mediacrawler_max_posts_per_keyword: int = 0
    # CDP Chrome startup can be slow on macOS when user-data dirs are warm.
    mediacrawler_browser_launch_timeout: int = 60
    # Keep search fast by default; enable only for deeper single-platform crawls.
    mediacrawler_comments_during_search: bool = False
    mediacrawler_max_comments_per_note: int = 20
    # Fetch comments for the top-N XHS posts after search; 0 disables comment fan-out.
    mediacrawler_fetch_comments_top_n: int = 5

    # ── Agent behaviour ───────────────────────────────────────────────────────
    max_iterations: int = 2
    default_platforms: str = "xhs,zhihu"
    cache_ttl_seconds: int = 86_400  # 24 hours
    # True actively validates every requested platform before a chat research run.
    chat_auth_active_preflight: bool = False
    auth_probe_timeout_seconds: float = 75.0
    auth_probe_cache_ttl_seconds: int = 1800
    auth_browser_lock_timeout_seconds: float = 120.0
    auth_recovery_attempt_ttl_hours: int = 24

    # ── Local research workspace ──────────────────────────────────────────────
    workspace_db_path: str = Field(default="", alias="WORKSPACE_DB_PATH")
    workspace_evidence_retention: str = "excerpt"  # metadata | excerpt
    workspace_evidence_excerpt_chars: int = 240

    # ── Generic web search / WebRAG ───────────────────────────────────────────
    web_search_enabled: bool = True
    web_search_provider: str = "duckduckgo_html"  # duckduckgo_html | disabled
    web_search_max_queries: int = 3
    web_search_results_per_query: int = 3
    web_search_max_documents: int = 6
    web_search_timeout_seconds: float = 10.0
    web_search_user_agent: str = "green-flags/0.1 (+https://github.com/)"

    # ── Rate limiting ─────────────────────────────────────────────────────────
    global_rate_limit_rpm: int = 20
    per_platform_delay_seconds: float = 3.0
    max_concurrent_mcp_calls: int = 4

    @field_validator("mcp_server_path", mode="after")
    @classmethod
    def resolve_mcp_server_path(cls, value: str) -> str:
        """Resolve MCP cwd from repo root so it works regardless of shell cwd."""
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = (_REPO_ROOT / path).resolve()
        if path.is_dir():
            return str(path)
        fallback = _REPO_ROOT / "mcp-server"
        if fallback.is_dir():
            return str(fallback.resolve())
        return str(path)

    @field_validator("workspace_db_path", mode="after")
    @classmethod
    def require_absolute_workspace_db_path(cls, value: str) -> str:
        raw = value.strip()
        if not raw:
            return ""
        path = Path(raw).expanduser()
        if not path.is_absolute():
            raise ValueError("WORKSPACE_DB_PATH must be an absolute path")
        return str(path.resolve())

    @model_validator(mode="after")
    def keep_legacy_and_workspace_databases_distinct(self) -> "Settings":
        legacy = Path(self.sqlite_path).expanduser()
        if not legacy.is_absolute():
            legacy = (_REPO_ROOT / legacy).resolve()
        if self.workspace_db_path and legacy == Path(self.workspace_db_path):
            raise ValueError("SQLITE_PATH and WORKSPACE_DB_PATH must remain distinct")
        return self

    @property
    def is_demo_mode(self) -> bool:
        return self.app_env == AppEnv.DEMO

    @property
    def default_platform_list(self) -> list[str]:
        return [p.strip() for p in self.default_platforms.split(",") if p.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
