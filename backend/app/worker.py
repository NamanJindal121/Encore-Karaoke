"""Remote GPU worker: takes jobs from the hosted server and processes them on this machine.

    python -m app.worker

Reads KARAOKE_SERVER_URL and KARAOKE_WORKER_TOKEN from the environment or backend/worker.env.
Only makes outgoing requests, so it works from behind any home router. Downloads from YouTube
happen here, on a home connection YouTube doesn't block.

Built to run all the time with no cost while idle: this process only polls the server and never
touches the GPU. Jobs run in a child process that loads the models, keeps them for further jobs,
and exits after a few idle minutes, which is the only way to fully release GPU memory (PyTorch
keeps the GPU initialised for the life of a process). It also stands aside while the local
all-in-one app is running, since both loading the models would exhaust memory.
"""
import http.client
import json
import logging
import multiprocessing as mp
import os
import queue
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
IDLE_POLL_SEC = 12
OFFLINE_RETRY_SEC = 15
# The processing child exits (freeing GPU and RAM) after this long without a job.
CHILD_IDLE_EXIT_SEC = int(os.environ.get("KARAOKE_WORKER_IDLE_EXIT", 300))
LOCAL_APP_STATUS = "http://127.0.0.1:8000/api/status"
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


def _fetch_source(server: Server, song_id: str, source: dict, out: Path, report: "Reporter") -> dict:
    """Get the audio the server already downloaded. On any problem return {} and the pipeline
    downloads from YouTube itself, as it always did."""
    try:
        report("downloading", 0.0)
        _, data = server.retrying("GET", f"/api/worker/jobs/{song_id}/source", timeout=300)
        path = out / Path(source["name"]).name
        path.write_bytes(data)
        report("downloading", 1.0)
        log.info("[%s] fetched the server's download (%d KB)", song_id, len(data) // 1024)
        return {"_source_path": str(path), "_source_info": source.get("info") or {}}
    except Exception as e:  # noqa: BLE001
        log.warning("[%s] couldn't fetch the server's download (%s); downloading from YouTube", song_id, e)
        return {}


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
            source = meta.pop("_source", None)
            if source:
                meta.update(_fetch_source(server, song_id, source, out, report))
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


def _child(url: str, token: str, jobs_q, done_q):
    """Processing process: loads models on demand, runs jobs, exits when idle to free the GPU."""
    server = Server(url, token)
    while True:
        try:
            kind, meta = jobs_q.get(timeout=CHILD_IDLE_EXIT_SEC)
        except queue.Empty:
            log.info("No jobs for %d s; releasing GPU and memory", CHILD_IDLE_EXIT_SEC)
            return
        run_job(server, kind, meta)
        done_q.put(meta["id"])


def _local_app_running() -> bool:
    """Is the all-in-one app (scripts/start.sh) up? It loads its own models."""
    try:
        with urllib.request.urlopen(LOCAL_APP_STATUS, timeout=1) as r:
            return json.load(r).get("role") == "all"
    except Exception:  # noqa: BLE001 — not running
        return False


def main():
    _load_env()
    url, token = os.environ.get("KARAOKE_SERVER_URL"), os.environ.get("KARAOKE_WORKER_TOKEN")
    if not url or not token:
        raise SystemExit(f"Set KARAOKE_SERVER_URL and KARAOKE_WORKER_TOKEN (environment or {ENV_FILE})")
    server = Server(url, token)
    ctx = mp.get_context("spawn")  # a fresh interpreter: nothing GPU-related leaks into this process
    child = jobs_q = done_q = None

    log.info("Worker started; taking jobs from %s", server.url)
    online = paused = None
    while True:
        if _local_app_running():
            if not paused:
                log.info("Local app is running; pausing until it stops")
            paused = True
            time.sleep(IDLE_POLL_SEC)
            continue
        if paused:
            log.info("Local app stopped; resuming")
        paused = False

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
        kind, meta = job["kind"], job["song"]
        if job.get("source"):
            meta["_source"] = job["source"]
        if child is None or not child.is_alive():
            log.info("Starting processing process (loads models)")
            jobs_q, done_q = ctx.Queue(), ctx.Queue()
            child = ctx.Process(target=_child, args=(server.url, server.token, jobs_q, done_q),
                                name="encore-processing", daemon=True)
            child.start()
        jobs_q.put((kind, meta))
        while True:  # wait for this job; the child reports progress to the server itself
            try:
                done_q.get(timeout=2)
                break
            except queue.Empty:
                if not child.is_alive():
                    log.error("[%s] processing process died (exit %s)", meta["id"], child.exitcode)
                    try:
                        _finish(server, meta["id"], kind, ok=False,
                                error="The laptop's processing crashed (out of memory?). Retry to try again.")
                    except Exception:  # noqa: BLE001 — the server requeues it once it goes stale
                        log.exception("[%s] couldn't report the crash", meta["id"])
                    break


if __name__ == "__main__":
    main()
