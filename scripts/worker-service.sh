#!/usr/bin/env bash
# Always-on launcher for the GPU worker, started at Windows login (see README, "Hosting").
# One instance only, restarts the worker if it ever exits, logs to ~/.local/state/encore/worker.log.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STATE="$HOME/.local/state/encore"
mkdir -p "$STATE"

exec 9>"$STATE/worker.lock"
flock -n 9 || exit 0  # already running

[[ -f "$STATE/worker.log" ]] && mv -f "$STATE/worker.log" "$STATE/worker.log.1"
exec >>"$STATE/worker.log" 2>&1

export PATH="$HOME/.local/bin:$PATH"  # uv
cd "$ROOT/backend"
while true; do
  echo "=== worker starting $(date '+%F %T')"
  uv run python -m app.worker
  echo "=== worker exited ($?); restarting in 15 s"
  sleep 15
done
