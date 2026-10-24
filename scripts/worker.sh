#!/usr/bin/env bash
# Run the GPU worker: takes new songs and lyrics jobs from the hosted server and processes them here.
# Needs backend/worker.env (KARAOKE_SERVER_URL, KARAOKE_WORKER_TOKEN). Keeps retrying while offline.
set -euo pipefail
cd "$(dirname "$0")/../backend"
exec uv run python -m app.worker
