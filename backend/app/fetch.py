"""Server role: download each queued song's audio on the server itself (KARAOKE_SERVER_DOWNLOAD=1).

The GPU worker then fetches this few-MB file from the server instead of going to YouTube, so songs
download the moment they're added, even while the worker's laptop is off. Cloud servers usually hit
YouTube's bot check, so this normally runs through KARAOKE_YTDLP_PROXY (e.g. Cloudflare WARP).

Flow: enqueue() sets the row to 'downloading' and calls submit(); when the download is done (or fails)
the row becomes 'queued' and a worker can claim it. Without a server copy the worker simply downloads
the song itself, exactly as before, so a failure here never blocks a song.
"""
import json
import logging
import queue
import shutil
import threading
import time
from pathlib import Path

from . import db, jobs
from .config import INCOMING_DIR
from .pipeline import download

log = logging.getLogger(__name__)

_queue: "queue.Queue[str]" = queue.Queue()
_started = False
_start_lock = threading.Lock()
# Songs this downloader is responsible for (waiting or downloading): {song_id: time submitted}.
# The worker's claim leaves these alone even when they've been quiet for a while.
_pending: dict[str, float] = {}
_pending_lock = threading.Lock()
# Past this, a song the server still hasn't finished is fair game for the worker (a stuck download).
MAX_PENDING_SEC = 15 * 60
# yt-dlp info the lyrics search uses. Not "source.json": source.* is the audio file.
INFO_FILE = "source_info.json"
# How often to mark a download as alive (the claim logic requeues rows quiet for 180 s).
TOUCH_EVERY_SEC = 15


def incoming_dir(song_id: str) -> Path:
    return INCOMING_DIR / song_id


def source_file(song_id: str) -> Path | None:
    """The server's downloaded audio for a song, if any."""
    found = [p for p in incoming_dir(song_id).glob("source.*") if not p.name.endswith((".part", ".ytdl"))]
    return found[0] if found else None


def source_info(song_id: str) -> dict:
    try:
        return json.loads((incoming_dir(song_id) / INFO_FILE).read_text())
    except (OSError, ValueError):
        return {}


def remove_source(song_id: str):
    shutil.rmtree(incoming_dir(song_id), ignore_errors=True)


def submit(song_id: str):
    _ensure_started()
    with _pending_lock:
        _pending[song_id] = time.time()
    _queue.put(song_id)


def in_progress() -> tuple[str, ...]:
    """Songs the server is still downloading or about to, for the worker's claim to leave alone."""
    cutoff = time.time() - MAX_PENDING_SEC
    with _pending_lock:
        return tuple(s for s, t in _pending.items() if t > cutoff)


def resume():
    """At startup: queued songs the server never got to download (it restarted with them waiting)
    go back to the downloader. Each is taken only if a worker hasn't claimed it in the meantime."""
    for song in db.list_all():
        if song["status"] == "queued" and source_file(song["id"]) is None:
            if db.set_status_if(song["id"], "queued", "downloading", song["updated_at"]):
                jobs._update(song["id"], "downloading", 0.0, persist=False)
                submit(song["id"])
                log.info("[%s] resuming the server download", song["id"])


def _ensure_started():
    global _started
    with _start_lock:
        if not _started:
            threading.Thread(target=_loop, name="server-download", daemon=True).start()
            _started = True


def _loop():
    while True:
        song_id = _queue.get()
        try:
            _fetch(song_id)
        except Exception:  # noqa: BLE001 — never let one song stop the downloader
            log.exception("[%s] server download crashed", song_id)
        finally:
            with _pending_lock:
                _pending.pop(song_id, None)
            _queue.task_done()


def _fetch(song_id: str):
    if not db.get(song_id):
        return  # deleted meanwhile
    stamp = db.touch(song_id)
    out = incoming_dir(song_id)
    out.mkdir(parents=True, exist_ok=True)

    if source_file(song_id) is None:
        last = [time.time()]

        def progress(p: float):
            nonlocal stamp
            jobs._update(song_id, "downloading", p, persist=False)
            if time.time() - last[0] > TOUCH_EVERY_SEC:
                last[0] = time.time()
                stamp = db.touch(song_id)

        t0 = time.time()
        try:
            path, info = download.download_source(song_id, out, progress)
            (out / INFO_FILE).write_text(json.dumps(info, ensure_ascii=False))
            log.info("[%s] server downloaded %s in %.1fs", song_id, path.name, time.time() - t0)
        except Exception as e:  # noqa: BLE001 — the worker downloads it itself instead
            remove_source(song_id)
            log.warning("[%s] server download failed (%s); the worker will download it", song_id,
                        str(e).splitlines()[0] if str(e) else type(e).__name__)

    if db.set_status_if(song_id, "downloading", "queued", stamp):
        jobs._update(song_id, "queued", 0.0, persist=False)
        return
    log.info("[%s] a worker already took this song; leaving it alone", song_id)
    song = db.get(song_id)
    if not song or song["status"] == "ready":
        # The worker finished (or the song was deleted) before this download did. Nobody will ask for
        # this copy, and the finish/delete that would normally remove it has already happened.
        remove_source(song_id)
