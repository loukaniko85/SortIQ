# Project Structure

```
SortIQ/
├── main.py                          # PyQt6 GUI application (~3,660 lines)
├── cli.py                           # Command-line interface
├── config.py                        # Legacy config shim + env/settings helpers (runtime settings in ~/.sortiq/settings.json)
├── VERSION                          # Single source of truth for the app version (currently 1.4)
├── requirements.txt                 # Runtime Python dependencies
├── requirements-dev.txt             # Test tooling (pytest, pytest-cov) + runtime requirements
├── sortiq.spec                      # PyInstaller spec (Windows .exe / macOS .app; Linux fallback)
│
├── core/                            # Core business logic
│   ├── paths.py                     # Destination/path containment helpers
│   ├── version.py                   # Reads the root VERSION file (single source of truth)
│   ├── matcher.py                   # Filename parsing + TMDB/TVDB/AniDB matching
│   ├── anidb.py                     # Optional native AniDB client with TMDB fallback
│   ├── renamer.py                   # Naming scheme token substitution + file operations
│   ├── history.py                   # Rename history, undo/redo (thread-safe)
│   ├── presets.py                   # Built-in + user naming scheme presets
│   ├── artwork.py                   # TMDB + FanArt.tv artwork downloader
│   ├── metadata_writer.py           # Embed tags into MP4/M4V and MKV files
│   ├── nfo_writer.py                # Kodi/Jellyfin/Emby NFO XML sidecar generation
│   ├── subtitle_fetcher.py          # OpenSubtitles REST API (hash + title search)
│   ├── duplicate_finder.py          # Content-hash duplicate detection
│   └── media_info.py                # MediaInfo extraction (resolution, codecs, channels)
│
├── api/                             # FastAPI REST backend (Docker / uvicorn)
│   ├── app.py                       # FastAPI app, router registration, health endpoint
│   ├── auth.py                      # API-key middleware (enabled by default; X-Api-Key / Bearer)
│   ├── security.py                  # Path-root validation + webhook URL sanitisation
│   ├── models.py                    # Pydantic request/response schemas
│   ├── jobs.py                      # Async batch job queue (JobQueue, Job, JobWorkerThread)
│   ├── watcher.py                   # Watch folder manager (WatcherManager, WatchFolder)
│   └── routes/
│       ├── media.py                 # /media — scan, parse, search, match, rename, auto-rename, stats, checksum
│       ├── jobs.py                  # /jobs — submit, list, get, stream (SSE), cancel, delete
│       ├── library.py               # /presets, /history — presets CRUD, undo/redo
│       ├── settings.py              # /settings — read and update settings + API keys
│       └── watchers.py              # /watchers — watch folder CRUD + start/pause/stop
│
├── tests/                           # pytest suite (core modules; no network or PyQt6 required)
│
├── assets/                          # Icons and images
│   ├── sortiq.png                   # App icon (source)
│   ├── sortiq_{16,24,32,48,64,128,256}.png
│   └── icon_b64.py                  # Base64-encoded icon for embedding in PyInstaller builds
│
├── .github/workflows/               # CI: build.yml (AppImage/Windows/macOS/Docker), opencode.yml
├── build_appimage.sh                # Linux AppImage build (niess/python-appimage + appimagetool)
├── build_windows.sh                 # Windows portable ZIP build (PyInstaller)
├── build_macos.sh                   # macOS arm64 DMG build (PyInstaller; Apple Silicon only)
├── run.sh                           # Development launcher (activates venv if present)
├── Dockerfile                       # Docker image (noVNC GUI + uvicorn API)
├── docker-compose.yml               # Compose file (GUI + API-only service)
├── docker-entrypoint.sh             # Container entrypoint (starts Xvfb, noVNC, uvicorn)
├── docker-run.sh                    # Convenience wrapper for docker run
├── .gitignore
├── .dockerignore
├── LICENSE                          # MIT
│
├── README.md
├── FEATURES.md
├── QUICKSTART.md
├── PROJECT_STRUCTURE.md
├── API.md
└── DOCKER.md
```

---

## Key components

### main.py — GUI

`SortIQApp(QMainWindow)` is the top-level window. All long-running operations are offloaded to `QThread` workers:

| Worker class | Responsibility |
|---|---|
| `MatchWorker` | Match files against TMDB/TVDB/AniDB in background |
| `RenameWorker` | Move/copy files, download artwork, write NFO/metadata |
| `FolderScanWorker` | Recursively scan a directory for media files |
| `SubtitleWorker` | Fetch subtitles from OpenSubtitles |
| `SonarrRadarrWorker` | Fetch wanted lists and trigger searches in Sonarr/Radarr |

Settings are persisted in `~/.sortiq/settings.json`. Rename history is in `~/.sortiq/history.json`.
The GUI reads the `VERSION` file at startup for the in-app version label.

### core/paths.py

Centralises the application data directory (`~/.sortiq`) so the GUI, CLI, API, tests, and future packaging use the same paths for `settings.json`, `history.json`, and `presets.json`.

### core/matcher.py

- Parses filenames with regex to extract title, year, season, episode
- Applies user-defined regex patterns (named groups `title`, `year`, `season`, `episode`, `episode_title`) before the built-in patterns
- Parses anime absolute episode numbers, maps them to Season 1/Episode N, and enriches episode titles from AniDB when enabled
- Queries the TMDB, TVDB, or AniDB APIs for metadata
- Per-session dict cache avoids duplicate API calls for the same show
- Supports multi-episode files (stacked `S01E01E02`, ranges `S01E01-E03`)
- `search_by_imdb_id()` for direct IMDb ID lookups
- `--language` / `SORTIQ_LANGUAGE` selects the metadata language

### core/anidb.py

Optional native AniDB client used when AniDB is enabled in Settings. Any failure
(network, rate limit, missing credentials, no result) falls back to TMDB so anime
renames still work without AniDB configured. Full AniDB authentication is listed
as upcoming work.

### core/renamer.py

- Substitutes naming scheme tokens (`{n}`, `{y}`, `{s}`, `{e}`, `{t}`, `{vf}`, `{vc}`, `{af}`, `{ac}`, `{bit}`, plus long aliases)
- Validates the scheme and reports unknown/malformed tokens before renaming
- Handles multi-episode titles joined with ` + `
- Sanitises filenames for cross-platform compatibility

### core/history.py

Thread-safe undo/redo stack backed by `~/.sortiq/history.json`. Uses `threading.Lock` to allow safe concurrent access from the rename worker thread and the GUI thread.

### api/auth.py

Starlette middleware that enforces `SORTIQ_API_KEY` (environment variable or
`sortiq_api_key` in `settings.json`). Authentication is enabled by default and
fails closed when no key is configured; `SORTIQ_AUTH_DISABLED=1` is the explicit
opt-out for trusted networks. Accepts `X-Api-Key` or
`Authorization: Bearer <key>` and leaves `/`, `/docs`, `/redoc`, `/openapi.json`,
and `/api/v1/health` public.

### api/security.py

Validates every filesystem path against `SORTIQ_ALLOWED_ROOTS` (defaults to
`/media` plus the user home) and blocks path traversal. Also resolves and rejects
webhook URLs that target private/loopback networks (SSRF protection).

### api/jobs.py

`JobQueue` manages a pool of async batch jobs. Each job runs in a `JobWorkerThread`, processes files sequentially, and supports cancellation via a stop flag. The queue dict is protected by a `threading.Lock`.

### api/watcher.py

`WatcherManager` owns a set of `WatchFolder` instances. Each `WatchFolder` runs a poll loop in a daemon thread, scanning its directory every `poll_interval_secs` seconds for files not yet seen, and submitting them to the job queue.

---

## Configuration and data

| Path | Contents |
|---|---|
| `~/.sortiq/settings.json` | API keys, Sonarr/Radarr/Prowlarr URLs, AniDB client settings, custom regex patterns, metadata language, default naming scheme and output dir |
| `~/.sortiq/history.json` | Rename history for undo/redo |
| `~/.sortiq/presets.json` | User-defined naming scheme presets |

API keys can also be provided as environment variables (`TMDB_API_KEY`, `TVDB_API_KEY`, `OPENSUBTITLES_API_KEY`, `SORTIQ_API_KEY`, `ANIDB_CLIENT`, `ANIDB_CLIENTVER`, `ANIDB_USERNAME`, `ANIDB_PASSWORD`). Environment variables are read first; values in `settings.json` are used when the corresponding environment variable is empty (the GUI writes saved keys into the environment for worker threads).

---

## Build outputs

| Script | Tool | Output |
|---|---|---|
| `build_appimage.sh` | python-appimage base + appimagetool | `SortIQ-<VERSION>-x86_64.AppImage` |
| `build_windows.sh` | PyInstaller | `SortIQ-<VERSION>-Windows.zip` |
| `build_macos.sh` | PyInstaller + create-dmg/hdiutil | `SortIQ-<VERSION>-macOS.dmg` (arm64) |
| `docker build` | Docker | `sortiq` Docker image |

`<VERSION>` is read from the repository's `VERSION` file (currently `1.4`), so
the same value is used by `main.py`, the build scripts, and `sortiq.spec`.
