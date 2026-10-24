"""Remote GPU worker: takes jobs from the hosted server and processes them on this machine.

    python -m app.worker

Reads KARAOKE_SERVER_URL and KARAOKE_WORKER_TOKEN from the environment or backend/worker.env.
Only makes outgoing requests, so it works from behind any home router. Downloads from YouTube
happen here, on a home connection YouTube doesn't block.
"""
import http.client
import json
import logging
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import jobs
from .config import LIBRARY_DIR

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("worker")

ENV_FILE = Path(__file__).resolve().parents[1] / "worker.env"
WORK_DIR = LIBRARY_DIR / "_remote"
IDLE_POLL_SEC = 3
OFFLINE_RETRY_SEC = 10
# Some routes to the server drop a share of new connections; retry those quickly before giving up.
QUICK_RETRY_DELAYS = (0.5, 1, 2)


def _transient(e: Exception) -> bool:
    """Network hiccups and a briefly unavailable server, as opposed to the server rejecting the request."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code in (502, 503, 504)  # proxy up, app restarting
    return isinstance(e, (urllib.error.URLError, ConnectionError, TimeoutError, http.client.HTTPException))


def _load_env():
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


class Server:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        self.token = token

    def request(self, method: str, path: str, payload: dict | None = None, body: bytes | None = None,
                timeout: float = 30) -> tuple[int, bytes]:
        headers = {"Authorization": f"Bearer {self.token}"}
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.url}{path}", data=body, method=method, headers=headers)
        for delay in (*QUICK_RETRY_DELAYS, None):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return r.status, r.read()
            except Exception as e:
                if delay is None or not _transient(e):
                    raise
                log.debug("%s %s: %s; retrying in %ss", method, path, e, delay)
                time.sleep(delay)
        raise AssertionError("unreachable")

    def retrying(self, *args, attempts: int = 4, **kwargs) -> tuple[int, bytes]:
        """For steps that must get through (uploads, finishing a job): on top of the quick retries,
        keep trying with longer waits through a longer outage."""
        for attempt in range(attempts):
            try:
                return self.request(*args, **kwargs)
            except Exception as e:
                if attempt == attempts - 1 or not _transient(e):
                    raise
                time.sleep(2 * 2**attempt)
        raise AssertionError("unreachable")


class Reporter:
    """Forwards pipeline progress to the server: on every stage change, otherwise at most once a second.
    Each report also tells the server the job is still alive."""

    def __init__(self, server: Server, song_id: str, kind: str):
        self.server, self.song_id, self.kind = server, song_id, kind
        self.lock = threading.Lock()
        self.last_status, self.last_sent = None, 0.0

    def __call__(self, status: str, progress: float):
        with self.lock:
            now = time.time()
            if status == self.last_status and now - self.last_sent < 1.0:
                return
            self.last_status, self.last_sent = status, now
        try:
            self.server.request("POST", f"/api/worker/jobs/{self.song_id}/progress",
                                {"kind": self.kind, "status": status, "progress": round(progress, 3)}, timeout=10)
        except Exception as e:  # noqa: BLE001 — progress is best-effort; the work carries on
            log.warning("progress update failed: %s", e)


def _upload(server: Server, song_id: str, path: Path):
    server.retrying("PUT", f"/api/worker/jobs/{song_id}/files/{path.name}", body=path.read_bytes(), timeout=300)


def _finish(server: Server, song_id: str, kind: str, ok: bool, error: str | None = None):
    server.retrying("POST", f"/api/worker/jobs/{song_id}/finish", {"kind": kind, "ok": ok, "error": error})


def run_job(server: Server, kind: str, meta: dict):
    song_id = meta["id"]
    out = WORK_DIR / song_id
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    report = Reporter(server, song_id, kind)
    try:
        if kind == "song":
            log.info("[%s] processing %r", song_id, meta["title"])
            jobs.run_song(meta, out, report)
            for name in ("vocals.m4a", "instrumental.m4a", "peaks.json", "lyrics.json"):
                _upload(server, song_id, out / name)
        else:
            log.info("[%s] rebuilding lyrics for %r", song_id, meta["title"])
            _, data = server.retrying("GET", f"/api/worker/jobs/{song_id}/files/vocals.m4a", timeout=300)
            (out / "vocals.m4a").write_bytes(data)
            lyr = jobs.make_lyrics(out / "vocals.m4a", meta, report)
            (out / "lyrics.json").write_text(json.dumps(lyr, ensure_ascii=False))
            _upload(server, song_id, out / "lyrics.json")
        _finish(server, song_id, kind, ok=True)
        log.info("[%s] %s job done", song_id, kind)
    except Exception as e:  # noqa: BLE001 — report any failure so the UI can offer a retry
        log.exception("[%s] %s job failed", song_id, kind)
        try:
            _finish(server, song_id, kind, ok=False, error=str(e).splitlines()[0] if str(e) else type(e).__name__)
        except Exception:  # noqa: BLE001 — server unreachable: it requeues the job once it goes stale
            log.exception("[%s] couldn't report the failure", song_id)
    finally:
        shutil.rmtree(out, ignore_errors=True)


def main():
    _load_env()
    url, token = os.environ.get("KARAOKE_SERVER_URL"), os.environ.get("KARAOKE_WORKER_TOKEN")
    if not url or not token:
        raise SystemExit(f"Set KARAOKE_SERVER_URL and KARAOKE_WORKER_TOKEN (environment or {ENV_FILE})")
    server = Server(url, token)

    from .pipeline import separate

    # Load the separation model now, so the first job doesn't wait for it.
    threading.Thread(target=separate.warmup, name="model-warmup", daemon=True).start()

    log.info("Worker started; taking jobs from %s", server.url)
    online = None
    while True:
        try:
            status, body = server.request("POST", "/api/worker/claim", {})
        except Exception as e:  # noqa: BLE001 — server down or no network: keep trying
            if online is not False:
                log.warning("Can't reach %s (%s); retrying every %ds", server.url, e, OFFLINE_RETRY_SEC)
            online = False
            time.sleep(OFFLINE_RETRY_SEC)
            continue
        if online is not True:
            log.info("Connected to %s", server.url)
        online = True
        if status == 204:
            time.sleep(IDLE_POLL_SEC)
            continue
        job = json.loads(body)
        run_job(server, job["kind"], job["song"])


if __name__ == "__main__":
    main()
