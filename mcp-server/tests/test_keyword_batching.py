"""Unit tests for keyword batching helpers."""

import json
from datetime import date

from media_crawler_mcp.adapters import mediacrawler_adapter as adapter_mod


def test_normalize_keywords_dedupes_and_strips():
    assert adapter_mod._normalize_keywords([" a ", "b", "a", ""]) == ["a", "b"]
    assert adapter_mod._normalize_keywords("solo") == ["solo"]


def test_read_xhs_jsonl_per_keyword_limit(tmp_path, monkeypatch):
    jsonl_dir = tmp_path / "data" / "xhs" / "jsonl"
    jsonl_dir.mkdir(parents=True)
    today = date.today().isoformat()
    jsonl_file = jsonl_dir / f"search_contents_{today}.jsonl"
    rows = [
        {"note_id": "1", "source_keyword": "kw1"},
        {"note_id": "2", "source_keyword": "kw1"},
        {"note_id": "3", "source_keyword": "kw2"},
        {"note_id": "4", "source_keyword": "kw2"},
    ]
    jsonl_file.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")

    monkeypatch.setattr(adapter_mod, "_MC_PATH", tmp_path)

    posts = adapter_mod._read_xhs_jsonl(["kw1", "kw2"], limit_per_keyword=1)
    assert [post["note_id"] for post in posts] == ["2", "4"]
