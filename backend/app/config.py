import os
import shutil
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]

# "all": one machine searches, processes and serves (local development).
# "server": the always-on host; it serves the app and queues jobs, and a remote worker
# (python -m app.worker on a GPU machine) claims and processes them.
ROLE = os.environ.get("KARAOKE_ROLE", "all")
WORKER_TOKEN = os.environ.get("KARAOKE_WORKER_TOKEN", "")
# Built frontend (npm run build), served at / when present.
STATIC_DIR = Path(os.environ.get("KARAOKE_STATIC_DIR", ROOT_DIR / "frontend" / "dist"))
LIBRARY_DIR = Path(os.environ.get("KARAOKE_LIBRARY_DIR", ROOT_DIR / "library"))
DB_PATH = Path(os.environ.get("KARAOKE_DB", ROOT_DIR / "library.db"))
# Server downloads waiting for the worker (KARAOKE_SERVER_DOWNLOAD). Kept outside the library so
# library syncs and /media never see these temporary files.
INCOMING_DIR = Path(os.environ.get("KARAOKE_INCOMING_DIR", ROOT_DIR / "incoming"))
MODEL_DIR = Path(os.environ.get("KARAOKE_MODEL_DIR", Path.home() / ".cache" / "audio-separator"))

SEPARATOR_MODEL = os.environ.get("KARAOKE_MODEL", "model_bs_roformer_ep_317_sdr_12.9755.ckpt")
SEPARATOR_OVERLAP = int(os.environ.get("KARAOKE_OVERLAP", 2))  # model default is 4; 2 is ~2x faster, ~0.1 dB SDR
WHISPER_MODEL = os.environ.get("KARAOKE_WHISPER_MODEL", "large-v3")
MAX_DURATION_SEC = int(os.environ.get("KARAOKE_MAX_DURATION", 15 * 60))
# Show Devanagari lyrics in Latin letters (Hinglish). 0 keeps the original script.
LYRICS_ROMANIZE = os.environ.get("KARAOKE_LYRICS_ROMANIZE", "1") == "1"
# Proxy for YouTube requests, e.g. http://127.0.0.1:40000 (Cloudflare WARP in proxy mode). Cloud servers
# get YouTube's "confirm you're not a bot" wall; this routes just yt-dlp around it.
YTDLP_PROXY = os.environ.get("KARAOKE_YTDLP_PROXY") or None
# Server role: download each song's audio here as soon as it's queued, so the worker only does GPU work.
# If the server's download fails, the worker downloads it itself as before.
SERVER_DOWNLOAD = ROLE == "server" and os.environ.get("KARAOKE_SERVER_DOWNLOAD", "0") == "1"
STEM_BITRATE = "256k"
PEAK_BUCKETS = 2400
STEMS = ("vocals", "instrumental")

LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
MODEL_DIR.mkdir(parents=True, exist_ok=True)

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
