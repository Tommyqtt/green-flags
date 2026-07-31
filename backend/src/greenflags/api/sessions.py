"""Session history endpoints.

The chat pipeline already persists sessions, topics, and messages into the local
SQLite workspace. These endpoints expose that history so the frontend can list
past conversations and replay a session's transcript.
"""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, model_validator

from greenflags.api.run_control import session_has_active_run
from greenflags.storage.qdrant_client import delete_topic_vectors
from greenflags.storage.research_workspace import ResearchWorkspaceStore

router = APIRouter()
logger = structlog.get_logger(__name__)


@router.get("/sessions")
async def list_sessions(limit: int = 50) -> dict[str, list[dict]]:
    """List recent chat sessions, newest first."""
    store = ResearchWorkspaceStore()
    sessions = await store.list_sessions(limit=max(1, min(limit, 200)))
    return {"sessions": sessions}


@router.get("/sessions/{session_id}")
async def get_session(session_id: str) -> dict:
    """Return the ordered message transcript for one session."""
    store = ResearchWorkspaceStore()
    detail = await store.get_session_detail(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="session not found")
    return detail


class SessionUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=60)
    conversation: dict[str, Any] | None = None

    @model_validator(mode="after")
    def require_one_field(self) -> SessionUpdateRequest:
        if self.title is None and self.conversation is None:
            raise ValueError("provide title and/or conversation")
        return self


@router.patch("/sessions/{session_id}")
async def update_session(session_id: str, payload: SessionUpdateRequest) -> dict[str, object]:
    """Rename a session and/or persist its conversation tree."""

    store = ResearchWorkspaceStore()
    updated: dict[str, object] = {"session_id": session_id}
    if payload.title is not None:
        renamed = await store.rename_session(session_id, payload.title)
        if not renamed:
            raise HTTPException(status_code=404, detail="session not found")
        updated["title"] = payload.title.strip()[:60]
    if payload.conversation is not None:
        saved = await store.save_session_conversation(session_id, payload.conversation)
        if not saved:
            raise HTTPException(status_code=404, detail="session not found")
        updated["conversation_saved"] = True
    return updated


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str) -> dict[str, object]:
    """Permanently delete one inactive chat session and its research memory."""

    if session_has_active_run(session_id):
        raise HTTPException(status_code=409, detail="pause the active run before deleting")
    store = ResearchWorkspaceStore()
    topic_ids = await store.delete_session(session_id)
    if topic_ids is None:
        raise HTTPException(status_code=404, detail="session not found")
    try:
        await delete_topic_vectors(topic_ids)
    except Exception as exc:  # pragma: no cover - Qdrant may be intentionally offline
        logger.info(
            "session_vector_cleanup_skipped",
            session_id=session_id,
            topic_count=len(topic_ids),
            error=str(exc),
        )
    return {"deleted": True, "session_id": session_id}
