"""FastAPI application entrypoint."""

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from avoidpit.api.chat import router as chat_router
from avoidpit.api.eval import router as eval_router
from avoidpit.api.health import router as health_router
from avoidpit.config import get_settings

logger = structlog.get_logger(__name__)
settings = get_settings()


def create_app() -> FastAPI:
    app = FastAPI(
        title="AvoidPit Agent API",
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
    app.include_router(chat_router, prefix="/api")
    app.include_router(eval_router, prefix="/api/eval")

    @app.on_event("startup")
    async def startup() -> None:
        logger.info("avoidpit_backend_started", env=settings.app_env.value)

    return app


app = create_app()
