"""FastAPI application entrypoint."""

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from greenflags.api.auth import router as auth_router
from greenflags.api.chat import router as chat_router
from greenflags.api.eval import router as eval_router
from greenflags.api.health import router as health_router
from greenflags.api.sessions import router as sessions_router
from greenflags.config import get_settings
from greenflags.storage.research_workspace import validate_configured_workspace

logger = structlog.get_logger(__name__)
settings = get_settings()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Green Flags Agent API",
        description="Multi-Agent backend for Chinese UGC pitfall research.",
        version="0.1.0",
        docs_url="/docs" if settings.app_env.value != "production" else None,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:8501", "http://localhost:3000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health_router)
    app.include_router(auth_router, prefix="/api")
    app.include_router(chat_router, prefix="/api")
    app.include_router(sessions_router, prefix="/api")
    app.include_router(eval_router, prefix="/api/eval")

    @app.on_event("startup")
    async def startup() -> None:
        workspace = validate_configured_workspace(settings.workspace_db_path)
        logger.info(
            "greenflags_backend_started",
            env=settings.app_env.value,
            workspace_db=str(workspace.path),
            workspace_schema=workspace.schema,
            workspace_sessions=workspace.session_count,
        )

    return app


app = create_app()
