# Docker Setup Guide

SortIQ runs entirely inside Docker. The GUI is accessible in any browser via noVNC. No X11 forwarding, no XQuartz, no VcXsrv needed.

| Service | URL |
|---------|-----|
| Browser GUI | http://localhost:6080/vnc.html |
| REST API + Swagger | http://localhost:8060/docs |

---

## All platforms — one command

```bash
# Prebuilt image
docker pull ghcr.io/loukaniko85/sortiq:latest
docker run -p 6080:6080 -p 8060:8060 \
  -e TMDB_API_KEY=your_key \
  -e SORTIQ_API_KEY=your_api_key \
  -v ~/Media:/media \
  ghcr.io/loukaniko85/sortiq:latest

# Or build locally and use the convenience wrapper
TMDB_API_KEY=your_key ./docker-run.sh
```

The wrapper builds the image on first run, starts everything, and opens your browser automatically.

---

## Authentication and generated credentials

Authentication is **enabled by default** and fails closed. The container
entrypoint generates an API key on first start and prints it (or reports that a
stored/environment key is in use), together with the noVNC/VNC password, in the
container startup log. Read it with:

```bash
docker logs sortiq
```

The generated API key is persisted with the settings volume
(`/home/sortiq/.sortiq` inside the container), so it survives container
restarts. The VNC password is generated at each container start unless you pin
it with `-e VNC_PASSWORD=<password>` (VNC passwords are limited to 8 characters).

To pin a known key instead:

```bash
docker run -p 6080:6080 -p 8060:8060 \
  -e TMDB_API_KEY=your_key \
  -e SORTIQ_API_KEY=your_api_key \
  -v ~/Media:/media \
  ghcr.io/loukaniko85/sortiq
```

Clients then send the key as `X-Api-Key: <key>` or
`Authorization: Bearer <key>`. Public paths that never require a key are `/`,
`/docs`, `/redoc`, `/openapi.json`, and `/api/v1/health`. A missing key returns
`401`; a wrong key returns `403`.

For an isolated/trusted network only, set `SORTIQ_AUTH_DISABLED=1` to disable
authentication explicitly. Never expose a disabled instance to the internet.
To rotate a generated key, remove the settings volume and recreate the
container.

---

## Linux

```bash
docker build -t sortiq .
TMDB_API_KEY=your_key MEDIA_DIR=/mnt/nas/movies ./docker-run.sh
```

---

## macOS

```bash
docker build -t sortiq .
TMDB_API_KEY=your_key ./docker-run.sh
# Browser opens automatically
```

No XQuartz needed — the display runs inside the container.

---

## Windows (WSL2 / PowerShell)

```bash
# WSL2
docker build -t sortiq .
TMDB_API_KEY=your_key ./docker-run.sh

# PowerShell
docker build -t sortiq .
$env:TMDB_API_KEY="your_key"; ./docker-run.sh
```

---

## docker compose

```bash
# GUI + API
TMDB_API_KEY=your_key docker compose up --build

# API only (headless, no GUI)
TMDB_API_KEY=your_key docker compose run --rm sortiq api
```

The compose file reads `TMDB_API_KEY`, `TVDB_API_KEY`,
`OPENSUBTITLES_API_KEY`, `XVFB_RESOLUTION`, and `MEDIA_DIR` from the
environment / `.env` file. Authentication is already on; set `SORTIQ_API_KEY`
in the service environment (or your `.env`) to pin a fixed key instead of using
the generated one. `SORTIQ_AUTH_DISABLED=1` is the trusted-network-only opt-out.

---

## Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `TMDB_API_KEY` | — | Required for matching. Free at themoviedb.org |
| `TVDB_API_KEY` | — | Optional. thetvdb.com |
| `OPENSUBTITLES_API_KEY` | — | Optional. For subtitle fetching |
| `SORTIQ_API_KEY` | generated in Docker | API key for all non-public endpoints |
| `SORTIQ_AUTH_DISABLED` | — | Set to `1`/`true` to disable API auth (trusted networks only) |
| `VNC_PASSWORD` | generated in Docker | noVNC/VNC password (8-character VNC limit) |
| `SORTIQ_ALLOWED_ROOTS` | `/media` + home | Comma-separated allowed roots for file operations |
| `SORTIQ_CORS_ORIGINS` | localhost defaults | Comma-separated allowed browser origins |
| `MEDIA_DIR` | `~/Media` | Host directory mounted at `/media` |
| `NOVNC_PORT` | `6080` | Browser GUI port |
| `API_PORT` | `8060` | REST API port |
| `XVFB_RESOLUTION` | `1440x900x24` | Virtual display resolution (see below) |

---

## Non-root containers

The image runs as the unprivileged **`sortiq`** user (UID 1000, home
`/home/sortiq`). Settings, history, and presets live in
`/home/sortiq/.sortiq`, so mount your host settings directory there:

```bash
mkdir -p ~/.sortiq
docker run -p 6080:6080 -p 8060:8060 \
  -e TMDB_API_KEY=your_key \
  -v ~/.sortiq:/home/sortiq/.sortiq \
  -v ~/Media:/media \
  ghcr.io/loukaniko85/sortiq
```

The host directories must be writable by UID/GID 1000 (or the UID you choose):

```bash
sudo chown -R 1000:1000 ~/.sortiq
```

To run as your own UID/GID instead of the image's `sortiq` user:

```bash
docker run --user "$(id -u):$(id -g)" \
  -p 6080:6080 -p 8060:8060 \
  -e HOME=/home/sortiq \
  -e TMDB_API_KEY=your_key \
  -e SORTIQ_API_KEY=your_api_key \
  -v ~/.sortiq:/home/sortiq/.sortiq \
  -v ~/Media:/media \
  ghcr.io/loukaniko85/sortiq
```

Notes:

- Mount the settings volume at `/home/sortiq/.sortiq`; `/root/.sortiq` is not
  used by this image. If an older `docker-run.sh` or compose file still mounts
  `/root/.sortiq`, update the container path in that file.
- The mounted media directory must be readable (and writable for move/rename
  operations) by the chosen UID/GID.
- Keep `SORTIQ_ALLOWED_ROOTS` in sync with the paths you mount — file operations
  outside the allowed roots are rejected with `403`.

---

## Changing the resolution (fixing black bars)

The black bars around the GUI in noVNC come from a mismatch between the virtual display and your browser window. Fix it by setting `XVFB_RESOLUTION` to match your screen:

```bash
# 1080p widescreen
XVFB_RESOLUTION=1920x1080x24 ./docker-run.sh

# 1440p
XVFB_RESOLUTION=2560x1440x24 ./docker-run.sh

# 1366x768 laptop
XVFB_RESOLUTION=1366x768x24 ./docker-run.sh

# docker compose — add to .env file or pass inline
XVFB_RESOLUTION=1920x1080x24 docker compose up
```

Then open noVNC with the `resize=scale` parameter to fill your browser window:

```
http://localhost:6080/vnc.html?resize=scale&autoconnect=1
```

The `docker-run.sh` script prints this URL automatically. Bookmark it.

> **Tip**: For the best experience, open noVNC in full-screen (F11 in most browsers) and let `resize=scale` handle the rest. The GUI will fill the entire viewport with no black bars.

---

## Volume mounts

| Host path | Container path | Purpose |
|-----------|----------------|---------|
| `~/.sortiq` | `/home/sortiq/.sortiq` | API keys, generated credentials, rename history, presets |
| `~/Media` (or `$MEDIA_DIR`) | `/media` | Your media files |

Inside the app (GUI or API), browse to `/media` to find your files.

---

## Headless API-only mode

No GUI, smaller resource footprint — ideal for NAS or server deployment:

```bash
docker run -d \
  --name sortiq-api \
  -p 8060:8060 \
  -e TMDB_API_KEY=your_key \
  -e SORTIQ_API_KEY=your_api_key \
  -v ~/.sortiq:/home/sortiq/.sortiq \
  -v /mnt/media:/media \
  ghcr.io/loukaniko85/sortiq api
```

Then automate with cron, n8n, Home Assistant, or any HTTP client. See [API.md](API.md).

---

## Troubleshooting

### GUI is cut off
Increase the virtual display size:
```bash
XVFB_RESOLUTION=1920x1080x24 ./docker-run.sh
```

### API returns 401/403
Authentication is enabled by default, but the request is missing a key or has
the wrong one. Read the generated key from the container log:
```bash
docker logs sortiq
```
Then send it as `X-Api-Key: <key>` or `Authorization: Bearer <key>`. If the log
shows no key, set `-e SORTIQ_API_KEY=...`; on a trusted network only, you can
set `-e SORTIQ_AUTH_DISABLED=1` instead.

### "no match found" for everything
Your TMDB API key may be missing or invalid. Check via API:
```bash
curl http://localhost:8060/api/v1/health
```
Or open the Settings dialog → API Keys tab.

### Container exits immediately
Check logs:
```bash
docker logs sortiq
```

### API returns 500
Check the API log inside the container:
```bash
docker exec sortiq cat /tmp/api.log
```

### Port conflict
```bash
NOVNC_PORT=6090 API_PORT=8001 ./docker-run.sh
```

### Rebuild cleanly
```bash
./docker-run.sh build
# or
docker build --no-cache -t sortiq .
```
