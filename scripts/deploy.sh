#!/usr/bin/env bash
# Push the app to the hosting server and restart it.
#
#   scripts/deploy.sh            # code + built frontend
#   scripts/deploy.sh --library  # also copy library/ and library.db (first deploy, or to re-sync)
#
# Server: the SSH host "encore-server" (an alias in ~/.ssh/config; or set DEPLOY_HOST=user@host),
# app in ~/encore, systemd service "encore".
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOST="${DEPLOY_HOST:-encore-server}"

echo "→ Building frontend"
(cd "$ROOT/frontend" && npm run build --silent)

echo "→ Syncing code to $HOST"
rsync -az --delete --exclude __pycache__ "$ROOT/backend/app" "$HOST:encore/backend/"
rsync -az "$ROOT/backend/pyproject.toml" "$ROOT/backend/uv.lock" "$HOST:encore/backend/"
rsync -az --delete "$ROOT/frontend/dist/" "$HOST:encore/frontend/dist/"

if [[ "${1:-}" == "--library" ]]; then
  echo "→ Syncing library"
  rsync -az --exclude _work --exclude _remote "$ROOT/library/" "$HOST:encore/library/"
  rsync -az "$ROOT/library.db" "$HOST:encore/library.db"
fi

echo "→ Installing dependencies and restarting"
ssh "$HOST" 'cd ~/encore/backend && ~/.local/bin/uv sync --frozen --quiet && sudo systemctl restart encore && sleep 2 && systemctl is-active encore'
