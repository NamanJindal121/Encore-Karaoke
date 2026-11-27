# Encore — Karaoke Studio

Search any song (YouTube Music's song catalogue) and get a karaoke version with two tracks, **vocals** and **instrumental**. Each track has its own waveform and volume slider. Vocals start muted, and synced lyrics highlight word by word as the song plays.

The first time you pick a song, it's downloaded and the vocals are separated on your GPU. The two tracks are saved to a local library, so after that the song plays instantly.

## Requirements

- Linux or WSL2 with an NVIDIA GPU and current drivers. Developed on an RTX 4060 Laptop (8 GB).
- Python 3.12, including the developer headers
- Node.js 22+
- [uv](https://docs.astral.sh/uv/) (Python package manager)
- ffmpeg

Install the system packages (needs your password):

```bash
sudo apt install -y ffmpeg python3-dev
```

## Setup

```bash
# Backend: installs FastAPI, yt-dlp, audio-separator and PyTorch built for CUDA 12.8
cd backend
uv sync
uv run python -c "import torch; print('CUDA:', torch.cuda.is_available())"   # should print True

# Frontend
cd ../frontend
npm install
```

The first song you process downloads two models:

- the vocal separation model, about 640 MB, into `~/.cache/audio-separator`
- the Whisper large-v3 lyrics model, about 3 GB, into `~/.cache/huggingface`

## Running

```bash
./scripts/dev.sh
```

This starts the backend at `http://127.0.0.1:8000` and the frontend at `http://localhost:5173`. Open the frontend URL in your browser. Ctrl+C stops both.

To run them separately:

```bash
cd backend  && uv run uvicorn app.main:app --port 8000
cd frontend && npm run dev
```

## Hosting (VM + laptop GPU)

The app can live on an always-on server, reachable at one URL from any device, while new songs are still processed on the laptop's GPU:

```
Browser ──HTTPS + password──► Server (Caddy → Encore, KARAOKE_ROLE=server)
                              app, library, search, lyric edits, job queue
                                    ▲  claims jobs, reports progress, uploads results
Laptop ─────────────────────────────┘  python -m app.worker: YouTube download,
                                       separation and lyrics on the GPU
```

The server needs no GPU. By default it doesn't download from YouTube either, since cloud IPs get YouTube's bot check, so the worker does the downloading. Songs requested while the laptop is off wait in the queue; the app shows **Waiting for laptop** until the worker connects. A job the worker stops reporting on for 3 minutes goes back in the queue.

**Optional: download on the server.** With `KARAOKE_SERVER_DOWNLOAD=1` in `server.env`, the server downloads each song's audio as soon as it's added, even while the laptop is off. The worker then fetches that file from the server and only does the GPU work. To get past the bot check, point `KARAOKE_YTDLP_PROXY` at a proxy that YouTube accepts, for example [Cloudflare WARP](https://developers.cloudflare.com/warp-client/) in proxy mode (`http://127.0.0.1:40000`). Downloads wait in `incoming/` until the worker has uploaded the finished tracks. If the server's download fails, the worker downloads the song itself as usual.

**Server** (Ubuntu, set up once): the app lives in `~/encore` and runs as the systemd service in [`deploy/encore.service`](deploy/encore.service). `~/encore/server.env` holds `KARAOKE_ROLE=server` and `KARAOKE_WORKER_TOKEN`. Caddy ([`deploy/Caddyfile.example`](deploy/Caddyfile.example)) provides HTTPS via Let's Encrypt on an `sslip.io` hostname and a password for everything except the worker's token-checked `/api/worker/*` paths. Ports 80 and 443 must be open in both the cloud firewall and the server's own.

**Invite link instead of a password:** [`deploy/Caddyfile.invite.example`](deploy/Caddyfile.invite.example) replaces the password prompt with a shared link (`https://<host>/?key=…`). Opening it once stores a cookie that lasts a year and is renewed on every visit, so after that each device opens the plain URL without a prompt. Visitors without the cookie see only an "Access required" page. Use it when guests' phones or a TV need to get in, for example with a QR code at a party. The trade-off: the link is a password anyone can forward, so revoking it means changing the key and the cookie value, which locks out every device until it gets the new link.

**Deploying changes** from the laptop:

```bash
./scripts/deploy.sh            # build the frontend, sync code, restart the server
./scripts/deploy.sh --library  # also copy library/ and library.db (first time only)
./scripts/sync-library.sh      # two-way merge of songs made on either side (never deletes)
```

**Worker** on the laptop: `backend/worker.env` (git-ignored) holds `KARAOKE_SERVER_URL` and `KARAOKE_WORKER_TOKEN`. Then:

```bash
./scripts/worker.sh
```

The worker is built to run all the time:
- **Idle cost:** about 50 MB of RAM and no GPU. It checks the server every ~12 s and never touches the GPU itself.
- **Jobs:** each one runs in a separate processing process that loads the models. That process stays for further jobs and exits after 5 minutes without one, which fully releases GPU memory.
- **Pausing:** it waits while the local all-in-one app (`./scripts/start.sh`) is running, so the two never load the models at the same time.

**Start with Windows:** `scripts/worker-service.sh` is the always-on launcher. It allows one instance only, restarts the worker if it exits, and logs to `~/.local/state/encore/worker.log` (the previous run is kept as `worker.log.1`). A hidden launcher in the Windows Startup folder runs it at login:

```
%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Encore Worker.vbs   (<distro>: see `wsl -l`)
  CreateObject("WScript.Shell").Run "wsl.exe -d <distro> --exec <repo>/scripts/worker-service.sh", 0, False
```

Delete that file to stop it starting automatically. To stop the running worker: `pkill -f worker-service.sh; pkill -f "app.worker"`.

On x86 machines `uv sync` installs the GPU stack; on the ARM server it's skipped automatically, so the server install stays small.

## Using it

1. Type a song or artist in the search box. Results appear as you type: only real songs, from YouTube Music's Songs catalogue (no jukeboxes, mixes or re-uploads), with artists, album and length.
2. Click **Make karaoke** on a result. Search steps aside for a card showing that song's progress and each stage: Downloading, Separating vocals, Finalizing, then Syncing lyrics.
3. When it's ready, the song loads paused and takes over the screen, with lyrics filling the space below the waveforms. Vocals are muted, so drag the left slider on the Vocals lane up to hear them. **Search** or **Library** in the header (or Ctrl+K) switches to browsing; **Now playing** brings the player back.
4. Click or drag on either waveform to seek.
5. Lyrics scroll under the waveforms. Click a line to jump to it; double-click it to fix its text (Enter or clicking away saves, Esc cancels). Corrections are saved to the song's `lyrics.json`; regenerating the song's lyrics replaces them. If they run early or late, use the **− / +** control in the lyrics header to shift them; each song remembers its setting. The captions button next to the time hides or shows the panel.
6. Processed songs stay in the **Library** tab. Each song remembers its own volume levels. Songs processed before lyrics were added get them automatically the first time you play them.

| Key | Action |
| --- | --- |
| Space | Play / pause |
| ← / → | Seek 5 s (hold Shift for 30 s) |
| V | Mute / unmute vocals |
| Ctrl+K or / | Focus search |

## How it works

```
Browser (React + Vite) ──/api, /media──> FastAPI (:8000)
                                           ├─ search   → YouTube Music songs search (ytmusicapi)
                                           ├─ worker   → download → separate (GPU) → encode → waveform peaks → lyrics (GPU)
                                           ├─ SQLite   → library.db (song info + status)
                                           └─ /media   → library/<videoId>/{vocals,instrumental}.m4a, peaks.json, lyrics.json
```

- **Separation:** done by [audio-separator](https://github.com/nomadkaraoke/python-audio-separator) with the BS-RoFormer model (`model_bs_roformer_ep_317_sdr_12.9755.ckpt`). The model loads onto the GPU once, when the server starts. Songs are processed one at a time.
- **Caching:** the YouTube video ID is the cache key. Asking for a song that's already processed returns it immediately. Asking for one that's already processing hands back the job in progress instead of starting another.
- **Lyrics:**
  - **Kugou first.** [Kugou](https://www.kugou.com) lyrics (KRC format) carry timing for every word. They're used only when Kugou has this exact recording: same song, a shared artist, length within ±2 s. Kugou's timestamps run slightly late, so each song is shifted by an offset measured from where singing actually starts in the separated vocals (typically −0.2 to −0.4 s). No Whisper is needed, so lyrics take a couple of seconds.
  - Otherwise, the lyrics text comes from [LRCLIB](https://lrclib.net), a free synced-lyrics database. The backend searches it with each part of the video title (YouTube titles like "Song - Movie | Actor | Singer" vary a lot), then scores matches by track name, artist and duration.
  - Entries with scraped junk (lines in a different script from the rest) are skipped.
  - English translations are skipped too. LRCLIB holds many translations of Hindi songs, filed under the original title and timed to the real song. A Latin-script entry that reads as English (judged by everyday English words like "you" and "the" against Hinglish ones like "hai" and "ke") is dropped when Whisper hears the vocals in Hindi, Urdu or another language written in a non-Latin script.
  - **Same cut as the video** (LRCLIB's duration matches within 3 s): LRCLIB's line timings are used as they are, and no line is dropped. [Whisper](https://github.com/SYSTRAN/faster-whisper) large-v3, through [stable-ts](https://github.com/jianfch/stable-ts), times the words of each line inside that line's own short audio window, so it can't drift into another verse. When Whisper can't place a line, for example romanized Hindi, its words are spread across the moments the separated vocals are actually singing.
  - **Different cut** (video edits, album vs film versions): the whole lyric is aligned once. Lines Whisper is confident about become anchors, runs of anchors with the same time shift become stretches, and the other lines are placed with their stretch's shift. Lines inside a section cut from the video are dropped.
  - If LRCLIB has nothing, Whisper transcribes the vocals itself, and the panel labels the result **Auto-transcribed**.
  - Script preference: romanized (Hinglish/Latin) versions are preferred, then Devanagari, then Arabic script. Any version that lines up with the audio in a preferred script wins over a less preferred one; When the best version is in Devanagari (no romanized one exists, or Whisper transcribed the song, which it does in Devanagari), the words are converted to Hinglish for display, e.g. "तू जो नज़रों के सामने" → "Tu jo nazron ke saamne". The conversion is rule-based (`pipeline/romanize.py`). It drops the inherent "a" the way speech does (कल → kal, नज़रों → nazron), but some compound words come out slightly off. Timing is unaffected, since alignment runs on the original Devanagari. Set `KARAOKE_LYRICS_ROMANIZE=0` to keep Devanagari.
- **Playback:** both tracks play on one Web Audio clock, so they stay in sync through play, pause and seek.
- **Waveforms:** drawn from precomputed peak data, so they appear instantly.
- **Interrupted jobs:** if the server stops in the middle of a song, that song is marked as failed on the next start and shows a **Retry** button.

## Configuration

All settings are optional environment variables for the backend:

| Variable | Default | Purpose |
| --- | --- | --- |
| `KARAOKE_LIBRARY_DIR` | `./library` | Where processed tracks are stored |
| `KARAOKE_DB` | `./library.db` | SQLite database file |
| `KARAOKE_MODEL_DIR` | `~/.cache/audio-separator` | Where the separation model is cached |
| `KARAOKE_MODEL` | `model_bs_roformer_ep_317_sdr_12.9755.ckpt` | Separation model |
| `KARAOKE_OVERLAP` | `2` | Chunk overlap. The model's own default is 4: about 2× slower for a barely audible gain (~0.1 dB SDR). |
| `KARAOKE_WHISPER_MODEL` | `large-v3` | Whisper model used for lyrics timing and transcription |
| `KARAOKE_MAX_DURATION` | `900` | Longest video allowed, in seconds |
| `KARAOKE_SERVER_DOWNLOAD` | `0` | Server role only: `1` downloads songs on the server, and the worker fetches them from there (see Hosting) |
| `KARAOKE_YTDLP_PROXY` | none | Proxy for all YouTube downloads, e.g. `http://127.0.0.1:40000` |
| `KARAOKE_INCOMING_DIR` | `./incoming` | Where server downloads wait for the worker |
| `KARAOKE_LYRICS_ROMANIZE` | `1` | Show Devanagari lyrics in Latin letters (Hinglish); `0` keeps Devanagari. Set it where lyrics are made: on the worker when hosting. |

## Command-line processing

To process a single video without the UI:

```bash
cd backend
uv run python -m app.cli <youtube_video_id>
```

To rebuild the lyrics of a song already in the library (prints each line with its timing):

```bash
uv run python -m app.cli lyrics <youtube_video_id>
```

## Project layout

```
backend/app/
  main.py          API routes, file serving for /media
  jobs.py          job queue, worker thread, progress tracking
  search.py        YouTube Music song search
  db.py            SQLite access
  config.py        paths and settings
  cli.py           command-line processing
  pipeline/        download.py, separate.py, encode.py, peaks.py, lyrics.py, kugou.py, romanize.py
frontend/src/
  App.tsx          tabs, search, library, job tracking
  audio/engine.ts  two-track Web Audio engine
  components/      Player, Lyrics, Waveform, VerticalSlider, ResultCard, SearchBar, ProgressRing
  styles/          tokens.css (colors, fonts), app.css
scripts/dev.sh     starts backend + frontend together
```

## Troubleshooting

- **`CUDA: False`:** check that `nvidia-smi` works inside WSL and that you're using the latest Windows NVIDIA driver. Don't install a separate Linux NVIDIA driver inside WSL.
- **Download fails:** YouTube changes often, so update yt-dlp: `cd backend && uv lock --upgrade-package yt-dlp && uv sync`.
- **Song fails with "Interrupted":** the server stopped while that song was processing. Click **Retry**.
- **Wrong or missing lyrics:** click **Try again** in the lyrics panel, or run `uv run python -m app.cli lyrics <id>` to see which LRCLIB entry was matched.
- **Whole WSL session gets killed while processing:** WSL ran out of memory. By default it gets half your laptop's RAM. Give it more in `C:\Users\<you>\.wslconfig` (`[wsl2]` then `memory=12GB`), and run `wsl --shutdown` from PowerShell.
- **Remove a song:** use the trash icon in the Library tab. It deletes the song's folder and its database entry.
