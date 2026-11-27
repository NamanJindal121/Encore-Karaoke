"""Endpoints a remote GPU worker uses to take jobs from this server and hand back results.

The worker (python -m app.worker, on the laptop) polls /claim, reports progress while it works,
uploads the finished files, then calls /finish. Every call must carry the worker token; these
paths are exempt from the browser password at the reverse proxy.
"""
import hmac
import json
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from . import db, fetch, jobs
from .config import WORKER_TOKEN

# A claimed job with no word from its worker for this long goes back in the queue.
STALE_AFTER_SEC = 180
# The worker polls every ~12 s (some requests get dropped on the way); quieter than this means it's off.
ONLINE_WITHIN_SEC = 45

RESULT_FILES = ("vocals.m4a", "instrumental.m4a", "peaks.json", "lyrics.json")

_last_seen = [0.0]


def worker_online() -> bool:
    return time.time() - _last_seen[0] < ONLINE_WITHIN_SEC


def _auth(authorization: str = Header("")):
    if not WORKER_TOKEN:
        raise HTTPException(503, "No worker token configured on this server")
    if not hmac.compare_digest(authorization, f"Bearer {WORKER_TOKEN}"):
        raise HTTPException(401, "Bad worker token")
    _last_seen[0] = time.time()


router = APIRouter(prefix="/api/worker", dependencies=[Depends(_auth)])


@router.post("/claim")
def claim():
    job = db.claim_job(STALE_AFTER_SEC, keep=fetch.in_progress())
    if not job:
        return Response(status_code=204)
    kind, song = job
    if kind == "song":
        jobs._update(song["id"], "downloading", 0.0, persist=False)
    else:
        jobs._update(song["id"], "lyrics", 0.0, persist=False)
    meta = {k: song[k] for k in ("id", "title", "channel", "duration", "thumbnail")}
    result = {"kind": kind, "song": meta}
    src = fetch.source_file(song["id"]) if kind == "song" else None
    if src:  # the server already downloaded the audio: the worker fetches it from /source
        result["source"] = {"name": src.name, "size": src.stat().st_size, "info": fetch.source_info(song["id"])}
    return result


class Progress(BaseModel):
    kind: str
    status: str
    progress: float


@router.post("/jobs/{song_id}/progress")
def progress(song_id: str, p: Progress):
    if p.kind == "song":
        jobs._update(song_id, p.status, p.progress)
        db.touch(song_id)
    else:
        jobs._update(song_id, "lyrics", p.progress, persist=False)
        db.touch_lyrics_claim(song_id)
    return {"ok": True}


@router.get("/jobs/{song_id}/files/vocals.m4a")
def vocals(song_id: str):
    path = jobs.song_dir(song_id) / "vocals.m4a"
    if not path.exists():
        raise HTTPException(404, "No vocals for this song")
    return FileResponse(path)


@router.get("/jobs/{song_id}/source")
def source(song_id: str):
    path = fetch.source_file(song_id)
    if not path:
        raise HTTPException(404, "The server has no download for this song")
    return FileResponse(path, filename=path.name)


@router.put("/jobs/{song_id}/files/{name}")
async def upload(song_id: str, name: str, request: Request):
    if name not in RESULT_FILES:
        raise HTTPException(400, "Unexpected file")
    if not db.get(song_id):
        raise HTTPException(404, "Song not found")
    out = jobs.song_dir(song_id)
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / f".{name}.upload"
    with tmp.open("wb") as f:
        async for chunk in request.stream():
            f.write(chunk)
    tmp.replace(out / name)  # atomic: players never see a half-written file
    return {"ok": True}


class Finish(BaseModel):
    kind: str
    ok: bool
    error: str | None = None


@router.post("/jobs/{song_id}/finish")
def finish(song_id: str, f: Finish):
    if f.kind == "lyrics":
        db.set_lyrics_pending(song_id, False)
        if not (jobs.song_dir(song_id) / "lyrics.json").exists():
            # Leave a "no lyrics" marker so the player stops waiting and offers a retry.
            (jobs.song_dir(song_id) / "lyrics.json").write_text(json.dumps({"source": "none", "lines": []}))
    elif f.ok:
        missing = [n for n in RESULT_FILES if not (jobs.song_dir(song_id) / n).exists()]
        if missing:
            jobs._update(song_id, "error", 0.0, f"Worker didn't upload {', '.join(missing)}")
        else:
            jobs._update(song_id, "ready", 1.0)
            fetch.remove_source(song_id)  # the stems replace it
    else:
        jobs._update(song_id, "error", 0.0, (f.error or "Processing failed")[:300])
    jobs.clear_state(song_id)
    return {"ok": True}
