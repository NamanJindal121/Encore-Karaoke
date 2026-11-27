#!/usr/bin/env bash
# Two-way sync of the song library between this machine and the hosting server.
#
#   scripts/sync-library.sh
#
# Song files are copied both ways, keeping the newer copy of each file (so lyric edits made on
# either side survive). Then each side's database gains the finished songs it was missing.
# Nothing is ever deleted.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# Server: the SSH host "encore-server" (an alias in ~/.ssh/config; or set DEPLOY_HOST=user@host).
HOST="${DEPLOY_HOST:-encore-server}"
REMOTE=encore
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# Retries: the route to the server drops some connections.
retry() { for i in 1 2 3 4; do "$@" && return 0; echo "  (retrying)" >&2; sleep 3; done; return 1; }

echo "→ Song files: laptop → server"
retry rsync -au --exclude _work --exclude _remote "$ROOT/library/" "$HOST:$REMOTE/library/"
echo "→ Song files: server → laptop"
retry rsync -au --exclude _work --exclude _remote "$HOST:$REMOTE/library/" "$ROOT/library/"

echo "→ Song lists"
retry scp -q "$HOST:$REMOTE/library.db" "$TMP/server.db"
retry scp -q "$ROOT/library.db" "$HOST:/tmp/encore-laptop.db"

# Adds every finished song from OTHER that TARGET lacks (or hasn't finished); prints how many.
cat > "$TMP/merge.py" <<'PY'
import sqlite3, sys

target, other = sys.argv[1], sys.argv[2]
db = sqlite3.connect(target)
db.execute("ATTACH ? AS other", (other,))
mine = [r[1] for r in db.execute("PRAGMA main.table_info(songs)")]
theirs = {r[1] for r in db.execute("PRAGMA other.table_info(songs)")}
names = ", ".join(c for c in mine if c in theirs)
cur = db.execute(
    f"INSERT OR REPLACE INTO main.songs ({names}) SELECT {names} FROM other.songs o "
    "WHERE o.status = 'ready' AND NOT EXISTS "
    "(SELECT 1 FROM main.songs m WHERE m.id = o.id AND m.status = 'ready')"
)
db.commit()
print(cur.rowcount)
PY
retry scp -q "$TMP/merge.py" "$HOST:/tmp/encore-merge.py"
added_here=$(python3 "$TMP/merge.py" "$ROOT/library.db" "$TMP/server.db")
added_there=$(retry ssh "$HOST" "python3 /tmp/encore-merge.py ~/$REMOTE/library.db /tmp/encore-laptop.db && rm -f /tmp/encore-merge.py /tmp/encore-laptop.db")
echo "✓ Added $added_here song(s) to this machine and $added_there to the server"
