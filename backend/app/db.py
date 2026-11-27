import sqlite3
import threading
import time
from contextlib import contextmanager

from .config import DB_PATH

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    channel     TEXT,
    duration    REAL,
    thumbnail   TEXT,
    status      TEXT NOT NULL,
    error       TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
"""

TERMINAL = ("ready", "error")
IN_FLIGHT = ("downloading", "separating", "encoding", "lyrics")

# Columns added after the first release; created on startup when missing.
# lyrics_pending: 0 = none, 1 = lyrics-only job queued, 2 = claimed by a worker.
MIGRATIONS = {
    "lyrics_pending": "ALTER TABLE songs ADD COLUMN lyrics_pending INTEGER NOT NULL DEFAULT 0",
    "lyrics_claimed_at": "ALTER TABLE songs ADD COLUMN lyrics_claimed_at REAL",
}


@contextmanager
def connect():
    with _lock:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def init(role: str = "all"):
    with connect() as conn:
        conn.executescript(SCHEMA)
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(songs)")}
        for name, ddl in MIGRATIONS.items():
            if name not in columns:
                conn.execute(ddl)
        if role == "server":
            # Jobs live in the database and a remote worker redoes anything it didn't finish.
            conn.execute(
                f"UPDATE songs SET status='queued', updated_at=? WHERE status IN ({','.join('?' * len(IN_FLIGHT))})",
                (time.time(), *IN_FLIGHT),
            )
            conn.execute("UPDATE songs SET lyrics_pending=1 WHERE lyrics_pending=2")
        else:
            # The in-process worker died with the server; those jobs will never finish.
            conn.execute(
                "UPDATE songs SET status='error', error='Interrupted — retry to process again', updated_at=? "
                "WHERE status NOT IN ('ready', 'error')",
                (time.time(),),
            )
            conn.execute("UPDATE songs SET lyrics_pending=0")


def get(song_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM songs WHERE id=?", (song_id,)).fetchone()
    return dict(row) if row else None


def get_many(ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    with connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM songs WHERE id IN ({','.join('?' * len(ids))})", ids
        ).fetchall()
    return {r["id"]: dict(r) for r in rows}


def list_all() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM songs ORDER BY updated_at DESC").fetchall()
    return [dict(r) for r in rows]


def upsert(song: dict):
    now = time.time()
    with connect() as conn:
        conn.execute(
            """INSERT INTO songs (id, title, channel, duration, thumbnail, status, error, created_at, updated_at)
               VALUES (:id, :title, :channel, :duration, :thumbnail, :status, NULL, :now, :now)
               ON CONFLICT(id) DO UPDATE SET
                 title=excluded.title, channel=excluded.channel, duration=excluded.duration,
                 thumbnail=excluded.thumbnail, status=excluded.status, error=NULL, updated_at=:now""",
            {**song, "now": now},
        )


def set_status(song_id: str, status: str, error: str | None = None):
    with connect() as conn:
        conn.execute(
            "UPDATE songs SET status=?, error=?, updated_at=? WHERE id=?",
            (status, error, time.time(), song_id),
        )


def set_status_if(song_id: str, expected: str, status: str, updated_at: float) -> bool:
    """Change status only if the row is still exactly as we last left it (same status and updated_at).

    The server's own download and a worker's claim both use 'downloading'; if a worker claimed the song
    in the meantime (after a stale requeue), its claim changed updated_at and this does nothing."""
    with connect() as conn:
        cur = conn.execute("UPDATE songs SET status=?, error=NULL, updated_at=? WHERE id=? AND status=? AND updated_at=?",
                           (status, time.time(), song_id, expected, updated_at))
        return cur.rowcount == 1


def touch(song_id: str) -> float:
    """Mark a job as alive (a worker reported progress). Returns the timestamp written."""
    now = time.time()
    with connect() as conn:
        conn.execute("UPDATE songs SET updated_at=? WHERE id=?", (now, song_id))
    return now


def set_lyrics_pending(song_id: str, pending: bool):
    with connect() as conn:
        conn.execute("UPDATE songs SET lyrics_pending=?, lyrics_claimed_at=NULL WHERE id=?", (int(pending), song_id))


def claim_job(stale_after: float, keep: tuple[str, ...] = ()) -> tuple[str, dict] | None:
    """Atomically hand the oldest waiting job to a worker: ("song" | "lyrics", song row).

    Jobs a worker claimed but stopped reporting on (laptop asleep, crash) for stale_after
    seconds go back in the queue first, except the songs in `keep` (the server's own downloads,
    which can sit quietly in its queue behind other songs).
    """
    now = time.time()
    with connect() as conn:
        conn.execute(
            f"UPDATE songs SET status='queued' WHERE status IN ({','.join('?' * len(IN_FLIGHT))}) AND updated_at < ?"
            f" AND id NOT IN ({','.join('?' * len(keep))})",
            (*IN_FLIGHT, now - stale_after, *keep),
        )
        conn.execute(
            "UPDATE songs SET lyrics_pending=1 WHERE lyrics_pending=2 AND lyrics_claimed_at < ?",
            (now - stale_after,),
        )
        row = conn.execute("SELECT * FROM songs WHERE status='queued' ORDER BY updated_at LIMIT 1").fetchone()
        if row:
            conn.execute("UPDATE songs SET status='downloading', error=NULL, updated_at=? WHERE id=?", (now, row["id"]))
            return "song", dict(row)
        row = conn.execute(
            "SELECT * FROM songs WHERE lyrics_pending=1 AND status='ready' ORDER BY updated_at LIMIT 1"
        ).fetchone()
        if row:
            conn.execute("UPDATE songs SET lyrics_pending=2, lyrics_claimed_at=? WHERE id=?", (now, row["id"]))
            return "lyrics", dict(row)
    return None


def touch_lyrics_claim(song_id: str):
    with connect() as conn:
        conn.execute("UPDATE songs SET lyrics_claimed_at=? WHERE id=? AND lyrics_pending=2", (time.time(), song_id))


def delete(song_id: str):
    with connect() as conn:
        conn.execute("DELETE FROM songs WHERE id=?", (song_id,))
