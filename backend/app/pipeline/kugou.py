"""Word-timed lyrics from Kugou (KRC format). Tried before LRCLIB + Whisper: when Kugou has the same
recording, its per-word timing is used as-is and Whisper never loads.

Only an exact match is accepted (same song, a shared artist, length within ±2 s): a near-miss
recording would give confidently wrong timing. Anything else returns None and the caller falls
back to LRCLIB + Whisper.
"""
import base64
import json
import logging
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib

log = logging.getLogger(__name__)

API = "https://lyrics.kugou.com"
# KRC payloads are XOR-scrambled with this fixed, publicly documented key.
KRC_KEY = bytes([64, 71, 97, 119, 94, 50, 116, 71, 81, 54, 49, 45, 206, 210, 110, 105])
MAX_LENGTH_DIFF_SEC = 2.0
MIN_LINES = 5
MIN_WORD_TIMED = 0.7

_LINE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
_WORD = re.compile(r"<(\d+),(\d+),\d+>([^<]*)")
# Credit lines Kugou puts before the lyrics ("Lyrics by：…", "作词：…").
_CREDIT = re.compile(
    r"^\s*(lyrics|lyricist|music|composed|composer|written|writer|produced|producer|arranged|arranger|"
    r"mixed|mixing|mastered|mastering|recorded|recording|vocals?|backing vocals|guitars?|bass|drums|"
    r"keyboards?|piano|strings|programming|engineer|op|sp|"
    r"作词|作曲|编曲|制作人|制作|混音|母带|录音|和声|监制|出品|吉他|贝斯|鼓|键盘|弦乐)[^:：]{0,30}[:：]",
    re.I,
)
_BRACKETS = re.compile(r"\s*[\(\[（【《].*?[\)\]）】》]")


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).casefold()
    return re.sub(r"[^\w]+", " ", s).strip()


def _clean_title(title: str) -> str:
    """'Channa Mereya (From "Ae Dil Hai Mushkil")' -> 'Channa Mereya'."""
    t = _BRACKETS.sub("", title)
    t = re.sub(r"\s+(feat\.?|ft\.?|featuring)\s.*$", "", t, flags=re.I)
    return t.strip(" -–—") or title


_CHANNEL_NOISE = re.compile(r"\s*-\s*Topic$|VEVO$|\s*Official$", re.I)


def _artists(s: str) -> set[str]:
    s = ", ".join(_CHANNEL_NOISE.sub("", part.strip()) for part in (s or "").split(","))
    return {_norm(a) for a in re.split(r",|、|&|/|;|\band\b|\bfeat\.?|\bft\.?|\bx\b", s, flags=re.I) if _norm(a)}


def _get_json(path: str, params: dict) -> dict:
    url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
            time.sleep(0.5 * 2**attempt)
    raise AssertionError("unreachable")


def search(keyword: str, duration_ms: int) -> list[dict]:
    data = _get_json("search", {"ver": 1, "man": "yes", "client": "pc", "keyword": keyword,
                                "duration": duration_ms, "hash": ""})
    return data.get("candidates") or []


def download(candidate: dict) -> str:
    data = _get_json("download", {"ver": 1, "client": "pc", "id": candidate["id"],
                                  "accesskey": candidate["accesskey"], "fmt": "krc", "charset": "utf8"})
    payload = base64.b64decode(data["content"])[4:]  # drop the "krc1" magic
    raw = bytes(b ^ KRC_KEY[i % len(KRC_KEY)] for i, b in enumerate(payload))
    return zlib.decompress(raw).decode("utf-8", "replace").lstrip("﻿")


def parse(krc: str, candidate: dict | None = None) -> list[dict]:
    """KRC lines '[start,dur]<offset,dur,0>word…' -> our lines, without the title and credit lines."""
    singer = _norm((candidate or {}).get("singer") or "")
    lines = []
    for raw in krc.splitlines():
        m = _LINE.match(raw.strip())
        if not m:
            continue
        start, dur = int(m.group(1)) / 1000, int(m.group(2)) / 1000
        tagged = _WORD.findall(m.group(3))
        text = "".join(w for _, _, w in tagged).strip() if tagged else m.group(3).strip()
        if not text or _CREDIT.match(text):
            continue
        # Kugou opens with "Title (中文) - Artist (中文)".
        if not lines and " - " in text and singer and singer.split()[0] in _norm(text):
            continue
        words = [
            {"start": round(start + int(o) / 1000, 3), "end": round(start + (int(o) + int(d)) / 1000, 3),
             "text": w.strip()}
            for o, d, w in tagged
            if w.strip()
        ]
        lines.append({"start": round(start, 3), "end": round(start + dur, 3), "text": text, "words": words})
    return lines


def find(title: str, artists: str | None, duration: float | None) -> dict | None:
    """Kugou lyrics for exactly this recording, or None. Never raises."""
    if not duration:
        return None
    ours = _artists(artists or "")
    primary = _CHANNEL_NOISE.sub("", re.split(r",|、|&", artists or "")[0]).strip()
    # Older uploads are titled "Artist – Song (Official Video)"; keep just the song.
    parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
    if len(parts) == 2 and primary and _norm(primary) in _norm(parts[0]):
        title = parts[1]
    clean = _clean_title(title)
    keyword = f"{primary} - {clean}" if primary else clean
    try:
        candidates = search(keyword, int(duration * 1000))
    except Exception as e:  # noqa: BLE001 — Kugou down or unreachable: fall back
        log.info("Kugou: search failed (%s)", e)
        return None

    def fits(c: dict) -> bool:
        if abs(c.get("duration", 0) / 1000 - duration) > MAX_LENGTH_DIFF_SEC:
            return False
        song, want = _norm(_clean_title(c.get("song") or "")), _norm(clean)
        if not song or not (want in song or song in want):
            return False
        return bool(ours & _artists(c.get("singer") or ""))

    matches = sorted((c for c in candidates if fits(c)), key=lambda c: abs(c["duration"] / 1000 - duration))
    if not matches:
        closest = min(candidates, key=lambda c: abs(c.get("duration", 0) / 1000 - duration), default=None)
        reason = (f"closest {closest.get('singer')} – {closest.get('song')} "
                  f"({closest.get('duration', 0) / 1000 - duration:+.1f} s)") if closest else "no results"
        log.info("Kugou: no exact match for %r (%s)", keyword, reason)
        return None

    best = matches[0]
    try:
        lines = parse(download(best), best)
    except Exception as e:  # noqa: BLE001 — bad payload or API change: fall back
        log.info("Kugou: download failed for %s – %s (%s)", best.get("singer"), best.get("song"), e)
        return None
    timed = sum(1 for line in lines if len(line["words"]) > 1 or (line["words"] and len(line["text"].split()) == 1))
    if len(lines) < MIN_LINES or timed < MIN_WORD_TIMED * len(lines):
        log.info("Kugou: %s – %s has too little word timing (%d/%d lines)", best.get("singer"), best.get("song"),
                 timed, len(lines))
        return None
    log.info("Kugou: %s – %s, length diff %+.1f s, %d lines", best.get("singer"), best.get("song"),
             best["duration"] / 1000 - duration, len(lines))
    # Kugou annotates names in Chinese ("Yellow (青涩)"); show the plain title.
    return {"artist": best.get("singer"), "track": _clean_title(best.get("song") or "") or None, "lines": lines}
