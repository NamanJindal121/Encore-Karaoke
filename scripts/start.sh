#!/usr/bin/env bash
# Run Encore entirely on this machine: builds the app, then serves it, the API and the GPU
# processing from one server at http://localhost:8000. Ctrl+C stops it.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
(cd "$ROOT/frontend" && npm run build --silent)
cd "$ROOT/backend"
echo "Encore: http://localhost:8000"
exec uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
