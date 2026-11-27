from pathlib import Path
from typing import Callable

import yt_dlp

import subprocess

from ..config import FFMPEG, MAX_DURATION_SEC, YTDLP_PROXY

# The parts of yt-dlp's info the pipeline uses (duration for estimates, track/artist for lyrics search).
INFO_KEYS = ("id", "title", "duration", "track", "artist", "artists", "album", "channel", "uploader")


class DownloadError(Exception):
    pass


def _base_opts() -> dict:
    opts = {"quiet": True, "no_warnings": True}
    if YTDLP_PROXY:
        opts["proxy"] = YTDLP_PROXY
    return opts


def slim_info(info: dict | None) -> dict:
    return {k: info.get(k) for k in INFO_KEYS if info and info.get(k) is not None}


def fetch_info(video_id: str) -> dict:
    with yt_dlp.YoutubeDL({**_base_opts(), "skip_download": True}) as ydl:
        return ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)


def _progress_hook(on_progress: Callable[[float], None]):
    def hook(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                on_progress(min(d.get("downloaded_bytes", 0) / total, 1.0))
    return hook


def download_source(video_id: str, dest_dir: Path, on_progress: Callable[[float], None]) -> tuple[Path, dict]:
    """Download the best audio stream as-is (no conversion) to dest_dir/source.<ext>.

    Used by the server so the GPU worker can fetch a few-MB file instead of going to YouTube."""
    for old in dest_dir.glob("source.*"):
        old.unlink()
    opts = {
        **_base_opts(),
        "format": "bestaudio/best",
        "outtmpl": str(dest_dir / "source.%(ext)s"),
        "progress_hooks": [_progress_hook(on_progress)],
        "match_filter": yt_dlp.utils.match_filter_func(f"duration <= {MAX_DURATION_SEC}"),
        "ignoreerrors": False,
        "noprogress": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
    found = [p for p in dest_dir.glob("source.*") if not p.name.endswith((".part", ".ytdl"))]
    if not found:
        if info and (info.get("duration") or 0) > MAX_DURATION_SEC:
            raise DownloadError(f"Video is longer than {MAX_DURATION_SEC // 60} minutes")
        raise DownloadError("Download failed — no audio produced")
    return found[0], slim_info(info)


def to_wav(source: Path, dest_dir: Path) -> Path:
    """Convert a downloaded audio file to dest_dir/original.wav (what the separator reads)."""
    wav = dest_dir / "original.wav"
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-vn", str(wav)],
                   check=True)
    return wav


def download_audio(video_id: str, dest_dir: Path, on_progress: Callable[[float], None]) -> tuple[Path, dict]:
    """Download the best audio stream and convert it to dest_dir/original.wav."""

    def hook(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                on_progress(min(d.get("downloaded_bytes", 0) / total, 1.0))

    opts = {
        **_base_opts(),
        "format": "bestaudio/best",
        "outtmpl": str(dest_dir / "original.%(ext)s"),
        "ffmpeg_location": FFMPEG,
        "progress_hooks": [hook],
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "wav"}],
        "match_filter": yt_dlp.utils.match_filter_func(f"duration <= {MAX_DURATION_SEC}"),
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)

    wav = dest_dir / "original.wav"
    if not wav.exists():
        if info and (info.get("duration") or 0) > MAX_DURATION_SEC:
            raise DownloadError(f"Video is longer than {MAX_DURATION_SEC // 60} minutes")
        raise DownloadError("Download failed — no audio produced")
    return wav, info
