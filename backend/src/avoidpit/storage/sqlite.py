"""SQLite async client for session logs and eval results."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite
import structlog

from avoidpit.config import get_settings

logger = structlog.get_logger(__name__)
settings = get_settings()

DDL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id  TEXT PRIMARY KEY,
    query       TEXT NOT NULL,
    report_json TEXT,
    created_at  TEXT NOT NULL,
    duration_ms REAL
);

CREATE TABLE IF NOT EXISTS eval_results (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          TEXT NOT NULL,
    query_id        TEXT NOT NULL,
    query           TEXT NOT NULL,
    score           REAL,
    topic_coverage  REAL,
    citation_density REAL,
    latency_ms      REAL,
    cost_yuan       REAL,
    result_json     TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trace_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    event_type  TEXT NOT NULL,
    payload     TEXT,
    created_at  TEXT NOT NULL
);
"""


async def get_db() -> aiosqlite.Connection:
    path = Path(settings.sqlite_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = await aiosqlite.connect(str(path))
    db.row_factory = aiosqlite.Row
    return db


async def init_db() -> None:
    async with await get_db() as db:
        await db.executescript(DDL)
        await db.commit()
    logger.info("sqlite_initialized", path=settings.sqlite_path)


async def log_session(session_id: str, query: str, report: dict | None, duration_ms: float) -> None:
    async with await get_db() as db:
        await db.execute(
            "INSERT OR REPLACE INTO sessions VALUES (?, ?, ?, ?, ?)",
            (session_id, query, json.dumps(report, ensure_ascii=False) if report else None,
             datetime.now(tz=timezone.utc).isoformat(), duration_ms),
        )
        await db.commit()
