#!/usr/bin/env bash
# Install MediaCrawler's requirements into the uv workspace venv.
# Run from repo root: ./scripts/install_mediacrawler_deps.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
uv pip install -r third_party/MediaCrawler/requirements.txt
echo "MediaCrawler deps installed into $(uv run python -c 'import sys; print(sys.executable)')"
