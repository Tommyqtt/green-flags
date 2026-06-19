"""Durable report audit file writer."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from greenflags.config import get_settings


def write_report_audit_files(
    report_payload: dict[str, Any],
    *,
    query: str,
    platforms: list[str],
    session_id: str,
    cache_hit: bool = False,
    audit_dir: Path | None = None,
) -> dict[str, Any]:
    """Persist the exact Markdown output plus JSON sidecar, returning enriched payload."""
    settings = get_settings()
    base_dir = audit_dir or Path(settings.report_audit_dir)
    base_dir.mkdir(parents=True, exist_ok=True)

    created_at = datetime.now(tz=UTC)
    stem = _audit_file_stem(created_at=created_at, query=query, session_id=session_id)
    markdown_path = base_dir / f"{stem}.md"
    json_path = base_dir / f"{stem}.json"

    audit_info = {
        "markdown_path": str(markdown_path.resolve()),
        "json_path": str(json_path.resolve()),
        "created_at": created_at.isoformat(),
        "session_id": session_id,
        "query_hash": _short_hash(query),
        "platforms": platforms,
        "cache_hit": cache_hit,
    }
    payload = {**report_payload, "audit": audit_info}

    markdown_path.write_text(payload.get("markdown", ""), encoding="utf-8")
    json_path.write_text(
        json.dumps(
            {
                "query": query,
                "platforms": platforms,
                "cache_hit": cache_hit,
                "report": payload,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return payload


def _audit_file_stem(*, created_at: datetime, query: str, session_id: str) -> str:
    timestamp = created_at.strftime("%Y%m%dT%H%M%SZ")
    session_slug = _slug(session_id)[:24] or "session"
    return f"report-{timestamp}-{session_slug}-{_short_hash(query)}"


def _slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-._")
    return slug.lower()


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
