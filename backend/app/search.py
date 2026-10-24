"""Song search via YouTube Music's "Songs" catalogue: real tracks only, no jukeboxes, mixes or
re-uploads. Results are the official audio, whose length usually matches LRCLIB's album version."""
import re
import threading

from ytmusicapi import YTMusic

_client: YTMusic | None = None
_lock = threading.Lock()

# YouTube Music cover URLs carry their size (…=w120-h120-…); ask for a sharper one.
_ART_SIZE = re.compile(r"=w\d+-h\d+")


def _ytmusic() -> YTMusic:
    global _client
    with _lock:
        if _client is None:
            _client = YTMusic()
        return _client


def _art(item: dict) -> str | None:
    thumbs = item.get("thumbnails") or []
    if not thumbs:
        return f"https://i.ytimg.com/vi/{item['videoId']}/hqdefault.jpg"
    url = max(thumbs, key=lambda t: t.get("width") or 0)["url"]
    return _ART_SIZE.sub("=w544-h544", url)


def search(query: str, limit: int = 12) -> list[dict]:
    results = []
    for item in _ytmusic().search(query, filter="songs", limit=limit):
        if not item.get("videoId") or item.get("isAvailable") is False:
            continue
        results.append(
            {
                "id": item["videoId"],
                "title": item.get("title") or "Untitled",
                "channel": ", ".join(a["name"] for a in item.get("artists") or [] if a.get("name")) or None,
                "album": (item.get("album") or {}).get("name"),
                "duration": item.get("duration_seconds"),
                "thumbnail": _art(item),
            }
        )
        if len(results) == limit:
            break
    return results
