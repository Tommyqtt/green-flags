"""Application settings loaded from environment variables / .env file."""

from enum import StrEnum
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppEnv(StrEnum):
    DEVELOPMENT = "development"
    DEMO = "demo"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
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
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")

    # ── LLM model routing ──────────────────────────────────────────────────────
    llm_planner_model: str = "deepseek/deepseek-chat"
    llm_filter_model: str = "deepseek/deepseek-chat"
    # Swap to "anthropic/claude-3-5-sonnet-20241022" for demos
    llm_synthesizer_model: str = "deepseek/deepseek-chat"
    llm_reflector_model: str = "deepseek/deepseek-chat"
    llm_judge_model: str = "openai/gpt-4o"

    # ── LangSmith ─────────────────────────────────────────────────────────────
    langsmith_api_key: str = ""
    langsmith_project: str = "green-flags"
    langsmith_tracing: bool = True

    # ── Storage ───────────────────────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379"
    qdrant_url: str = "http://localhost:6333"
    sqlite_path: str = "./data/greenflags.db"

    # ── MCP ───────────────────────────────────────────────────────────────────
    mcp_server_path: str = "./mcp-server"
    mcp_transport: str = "stdio"  # stdio | sse
    mcp_server_url: str = "http://localhost:8001"  # used when mcp_transport=sse

    # ── MediaCrawler cookies (populated via docs/mediacrawler-setup.md) ───────
    mediacrawler_headless: bool = True
    mediacrawler_user_data_dir: str = "./data/playwright"
    mediacrawler_xhs_cookie: str = ""
    mediacrawler_zhihu_cookie: str = ""
    mediacrawler_tieba_cookie: str = ""

    # ── Agent behaviour ───────────────────────────────────────────────────────
    max_iterations: int = 2
    default_platforms: str = "xhs,zhihu"
    cache_ttl_seconds: int = 86_400  # 24 hours

    # ── Rate limiting ─────────────────────────────────────────────────────────
    global_rate_limit_rpm: int = 20
    per_platform_delay_seconds: float = 3.0
    max_concurrent_mcp_calls: int = 4

    @property
    def is_demo_mode(self) -> bool:
        return self.app_env == AppEnv.DEMO

    @property
    def default_platform_list(self) -> list[str]:
        return [p.strip() for p in self.default_platforms.split(",") if p.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
