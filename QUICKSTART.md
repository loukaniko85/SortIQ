# Quick Start Guide

## Prerequisites

- **Python 3.11+** (Python 3.11 recommended — PyQt6 wheels are not published for Python 3.14)
- **TheMovieDB API Key** (free) — [themoviedb.org/settings/api](https://www.themoviedb.org/settings/api)

---

## Option A — Desktop app (recommended)

Download the pre-built binary for your platform from [Releases](../../releases):

```bash
# Linux
chmod +x SortIQ-*.AppImage && ./SortIQ-*.AppImage

# Windows — unzip, double-click SortIQ.exe

# macOS — open the .dmg, drag SortIQ to Applications
# Apple Silicon: native arm64 build. Intel: use the source install (arm64 DMG is unsupported).
```

Set your TMDB API key in **Settings → API Keys** (gear icon, or `Ctrl+,`).

---

## Option B — Docker (NAS / server / headless)

```bash
docker run -p 6080:6080 -p 8060:8060 \
  -e TMDB_API_KEY=your_key \
  -e SORTIQ_API_KEY=your_api_key \
  -v ~/Media:/media \
  ghcr.io/loukaniko85/sortiq

open http://localhost:6080/vnc.html   # Browser GUI
open http://localhost:8060/docs       # REST API docs
```

Authentication is on by default. If you omit `SORTIQ_API_KEY`, the entrypoint
generates one and prints it (with the generated VNC/noVNC password) in the
container log:

```bash
docker logs sortiq
```

Send the key as `X-Api-Key: <key>` or `Authorization: Bearer <key>`; `/`,
`/docs`, `/redoc`, `/openapi.json`, and `/api/v1/health` remain public. On a
trusted network only, `-e SORTIQ_AUTH_DISABLED=1` explicitly disables auth.

---

## Option C — Run from source

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

Or in a virtual environment:

```bash
python3 -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

For the test suite, also install the development requirements:

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest -q
```

### 2. Set your API key

**Preferred — environment variable:**

```bash
export TMDB_API_KEY=your_key   # Linux / macOS
set TMDB_API_KEY=your_key      # Windows cmd
```

**Alternative — in-app Settings:**
Launch the app and set the key via **Settings → API Keys** (`Ctrl+,`). It is saved to `~/.sortiq/settings.json`.

The REST API requires a key by default. Set one before starting `uvicorn`:

```bash
export SORTIQ_API_KEY=your_secret_key
# or, on a trusted local machine only:
# export SORTIQ_AUTH_DISABLED=1
```

### 3. Run

```bash
python3 main.py                      # GUI
uvicorn api.app:app --port 8060      # REST API only (port 8060)
python3 cli.py --help                # CLI
```

Add `-H "X-Api-Key: $SORTIQ_API_KEY"` to API calls (unless you set
`SORTIQ_AUTH_DISABLED=1`).

---

## Basic workflow

1. **Add files** — Click **Add Files** or **Add Folder**, or drag and drop into the window.

2. **Match** — Select your data source (TheMovieDB recommended), choose the metadata language, then click **Match Files** (`Ctrl+M`).

3. **Review** — Proposed new names appear in the right panel. Amber rows indicate two files that would collide.

4. **Rename** — Click **Rename Files** (`Ctrl+R`). Choose **Move** or **Copy** and whether to download artwork or write NFO sidecars.

5. **Undo** — `Ctrl+Z` reverses the last rename. **Undo Batch** reverses the entire last run.

---

## Building from source

```bash
# Linux AppImage
./build_appimage.sh
# → SortIQ-1.3-x86_64.AppImage

# Windows portable zip
./build_windows.sh
# → SortIQ-1.3-Windows.zip

# macOS arm64 DMG (Apple Silicon only; Intel Macs run from source)
./build_macos.sh
# → SortIQ-1.3-macOS.dmg

# Docker image
docker build -t sortiq .
```

All build scripts read the version from the `VERSION` file, so the output names
change automatically when that file is bumped.

---

## Troubleshooting

**"TMDB API key not configured" warning:**
- Set `TMDB_API_KEY` as an environment variable, or enter it in **Settings → API Keys**.
- Get a free key at [themoviedb.org/settings/api](https://www.themoviedb.org/settings/api).

**No matches found:**
- Enable **Clean Scene Names** to strip release tags before matching.
- Add a custom regex pattern in **Settings → Matching** for unusual release names.
- Try the manual search field — paste a title or an IMDb ID (`tt1234567`).
- Check your internet connection.

**API returns 401 / 403:**
- `SORTIQ_API_KEY` is set, but the request is missing the key or has the wrong one.
- Send `X-Api-Key: <key>` or `Authorization: Bearer <key>`.
- In Docker, read the generated key with `docker logs sortiq`.

**Import errors when running from source:**
- Ensure `pip install -r requirements.txt` completed without errors.
- Use Python 3.11 if you need the GUI — PyQt6 does not publish Python 3.14 wheels.
- Confirm with `python3 --version`.

**AppImage won't run on Linux:**
- Make it executable: `chmod +x SortIQ-*.AppImage`
- The AppImage runtime needs **libfuse2** (not `fuse`): `sudo apt-get install libfuse2` (Ubuntu/Debian; on newer Ubuntu releases the package may be named `libfuse2t64`).
- On GNOME Wayland or KDE, the AppImage runs natively; no extra steps needed.

**File dialog does not open (AppImage):**
- The AppImage uses Qt's built-in file picker. No native desktop portal is required.
