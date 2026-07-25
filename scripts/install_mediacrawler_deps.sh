#!/usr/bin/env bash
# Install MediaCrawler's requirements into the uv workspace venv.
# Run from repo root: ./scripts/install_mediacrawler_deps.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
uv pip install -r third_party/MediaCrawler/requirements.txt
# MediaCrawler's monkeypatch targets xhshow 0.1.x build_payload_array signature.
# xhshow>=0.2 adds hex_md5_path and breaks _patch_xhshow_a3_hash (TypeError on sign_state).
uv pip install 'xhshow==0.1.9'
echo "MediaCrawler deps installed into $(uv run python -c 'import sys; print(sys.executable)')"
