# SortIQ REST API

SortIQ ships a full REST API built on **FastAPI**. It gives you every capability of the GUI in a scriptable, automatable form — perfect for NAS setups, home media servers, CI pipelines, and unattended batch renaming.

**Swagger UI (interactive):** `http://localhost:8060/docs`
**ReDoc (readable):** `http://localhost:8060/redoc`
**OpenAPI JSON:** `http://localhost:8060/openapi.json`

---

## Authentication

Authentication is **enabled by default** and fails closed. Provide the expected
key in `SORTIQ_API_KEY` (environment variable) or as `sortiq_api_key` in
`~/.sortiq/settings.json`:

```bash
export SORTIQ_API_KEY=your_secret_key
```

Send it with either header — both are equivalent:

```bash
# Preferred
curl -H "X-Api-Key: $SORTIQ_API_KEY" http://localhost:8060/api/v1/health

# Bearer token
curl -H "Authorization: Bearer $SORTIQ_API_KEY" http://localhost:8060/api/v1/health
```

These paths stay public so health checks and the docs work without a key:

- `/`
- `/docs`, `/redoc`, `/openapi.json` (including Swagger/ReDoc assets)
- `/api/v1/health`

If no key is configured anywhere, non-public requests return **401** with an
explanation. A missing header also returns **401**; an incorrect key returns
**403**. Keys are compared in constant time.

For an isolated/trusted network only, set `SORTIQ_AUTH_DISABLED=1` to turn
authentication off explicitly. Never expose a disabled instance to the internet.

**Docker:** the entrypoint prints the generated API key (or reports that a
stored/environment key is in use) and the generated noVNC/VNC password at
startup. If you do not pass `SORTIQ_API_KEY`, a random key is generated and
persisted with the settings volume; read it with `docker logs sortiq`.

---

## Quick start

```bash
# Start the container (GUI + API)
docker run -p 6080:6080 -p 8060:8060 \
  -e TMDB_API_KEY=your_key \
  -e SORTIQ_API_KEY=your_api_key \
  -v ~/Media:/media \
  ghcr.io/loukaniko85/sortiq

# Check health (public)
curl http://localhost:8060/api/v1/health

# Set keys at runtime (no restart required)
curl -X PATCH http://localhost:8060/api/v1/settings \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{"tmdb_api_key": "your_key"}'
```

---

## Endpoints

All endpoints are prefixed with `/api/v1`.

### Health

| Method | Path | Description |
|--------|------|-------------|
| GET | `/health` | Health check — API key status, mediainfo availability |
| GET | `/naming-tokens` | Reference for all `{token}` placeholders |

### Media operations

| Method | Path | Description |
|--------|------|-------------|
| POST | `/media/scan` | Scan a directory for media files |
| POST | `/media/parse` | Parse a filename into structured metadata (no API calls) |
| POST | `/media/search` | Search TMDB for movies or TV shows |
| POST | `/media/match` | Match files against TMDB/TVDB — returns proposed names |
| POST | `/media/rename` | Match **and** rename files in one synchronous call |
| POST | `/media/auto-rename` | Scan directory + match + rename in one call |
| POST | `/media/stats` | Library statistics: file count, size, breakdown by extension and resolution |
| POST | `/media/checksum` | Compute MD5/SHA1/SHA256 checksums with optional sidecar files |

### Batch jobs (async)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/jobs` | Submit a batch rename job — returns `202 Accepted` with `job_id` |
| GET | `/jobs` | List all jobs |
| GET | `/jobs/{job_id}` | Get job detail, progress, per-file results, and log |
| GET | `/jobs/{job_id}/stream` | Stream live progress as Server-Sent Events (SSE) |
| POST | `/jobs/{job_id}/cancel` | Cancel a running job |
| DELETE | `/jobs/{job_id}` | Remove a job record (`204`) |

### Watch folders

| Method | Path | Description |
|--------|------|-------------|
| POST | `/watchers` | Create a watch folder (auto-rename new media files) — `201` |
| GET | `/watchers` | List all configured watch folders |
| GET | `/watchers/{watcher_id}` | Get watch folder status and statistics |
| POST | `/watchers/{watcher_id}/start` | Start or resume a paused/stopped watcher |
| POST | `/watchers/{watcher_id}/pause` | Pause a watcher (keeps seen-file history) |
| POST | `/watchers/{watcher_id}/stop` | Stop a watcher |
| DELETE | `/watchers/{watcher_id}` | Stop and remove a watch folder (`204`) |

### Presets

| Method | Path | Description |
|--------|------|-------------|
| GET | `/presets` | List all naming scheme presets (built-in + user) |
| POST | `/presets` | Create or update a preset (`201`) |
| DELETE | `/presets/{name}` | Delete a user preset (`204`; built-in presets cannot be deleted) |

### History

| Method | Path | Description |
|--------|------|-------------|
| GET | `/history` | Get rename history with undo/redo availability |
| POST | `/history/undo` | Undo the most recent rename |
| POST | `/history/redo` | Redo a previously undone rename |
| DELETE | `/history` | Clear all rename history (`204`) |

### Settings

| Method | Path | Description |
|--------|------|-------------|
| GET | `/settings` | Read current settings (key values never returned — only set/not-set status) |
| PATCH | `/settings` | Update settings — partial update, only provided fields changed |
| POST | `/settings/keys` | Convenience alias for `PATCH /settings` |

---

## Naming scheme tokens

| Token | Description | Example output |
|-------|-------------|----------------|
| `{n}` | Title (movie or show name) | `Breaking Bad` |
| `{y}` | Year | `2008` |
| `{t}` | Episode title (multi-episode: joined with ` + `) | `Pilot + Cat's in the Bag` |
| `{s}` | Season number, zero-padded | `01` |
| `{e}` | Episode number or range | `E01` or `E01-E03` |
| `{s00e00}` | Season + episode combined | `S01E01` or `S01E01-E03` |
| `{vf}` | Video resolution | `1080p`, `720p`, `4K` |
| `{vc}` | Video codec | `x264`, `x265`, `HEVC` |
| `{af}` | Audio codec | `AAC`, `AC3`, `DTS` |
| `{ac}` | Audio channels | `5.1`, `2.0` |
| `{bit}` | Bit depth | `10` |

Long aliases are also accepted: `{resolution}`, `{video_codec}`, `{audio_codec}`,
`{channels}`, `{bit_depth}`. Unknown or malformed tokens are reported by
naming-token validation before a rename runs.

### Built-in preset schemes

| Preset | Scheme |
|--------|--------|
| Plex - Movie | `{n} ({y})` |
| Plex - Movie (folder) | `{n} ({y})/{n} ({y})` |
| Plex - TV | `{n}/Season {s}/{n} - {s00e00} - {t}` |
| Plex - TV (no title) | `{n}/Season {s}/{n} - {s00e00}` |
| Kodi - Movie | `{n} ({y})/{n} ({y})` |
| Kodi - TV | `{n}/Season {s}/{n} S{s00e00}` |
| Jellyfin - Movie | `{n} ({y})` |
| Jellyfin - TV | `{n}/Season {s}/{s00e00} - {t}` |
| FileBot Style | `{n}.{y}.{vf}.{vc}.{af}` |
| FileBot Style (TV) | `{n}/Season {s}/{n}.{s00e00}.{vf}.{vc}.{af}` |
| Anime - Simple | `[{n}] {s00e00} - {t}` |
| Anime - Detailed | `[{n}] {s00e00} - {t} [{vf}][{vc}]` |
| Simple | `{n} ({y})` |
| Detailed | `{n} ({y}) [{vf}] [{vc}] [{af}] [{ac}]` |
| Technical | `{n}.{y}.{vf}.{vc}.{af}.{ac}` |

---

## Workflow examples

### 1 — Preview renames before committing

```bash
curl -s -X POST http://localhost:8060/api/v1/media/rename \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{
    "files": ["/media/Downloads/Inception.2010.BluRay.1080p.mkv"],
    "naming_scheme": "{n} ({y})",
    "dry_run": true
  }' | python3 -m json.tool
```

### 2 — Batch rename a whole folder (synchronous)

```bash
curl -s -X POST http://localhost:8060/api/v1/media/rename \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{
    "files": ["/media/Downloads/Movies/"],
    "naming_scheme": "{n} ({y})",
    "output_dir": "/media/Movies",
    "operation": "move",
    "download_artwork": true,
    "write_metadata": true
  }'
```

### 3 — Auto-rename a directory in one call

```bash
curl -s -X POST http://localhost:8060/api/v1/media/auto-rename \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{
    "directory": "/media/Downloads/TV",
    "naming_scheme": "{n}/Season {s}/{n} - {s00e00} - {t}",
    "output_dir": "/media/TV",
    "operation": "move",
    "dry_run": true
  }' | python3 -m json.tool
```

### 4 — Submit async batch job and poll for progress

`POST /jobs` returns **`202 Accepted`** immediately with a `job_id`.

```bash
# Submit
JOB=$(curl -s -X POST http://localhost:8060/api/v1/jobs \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{
    "files": ["/media/Downloads/TV/"],
    "naming_scheme": "{n}/Season {s}/{n} - {s00e00} - {t}",
    "output_dir": "/media/TV",
    "operation": "move",
    "data_source": "TheMovieDB"
  }')

JOB_ID=$(echo $JOB | python3 -c "import sys,json; print(json.load(sys.stdin)['job_id'])")
echo "Job ID: $JOB_ID"

# Poll
while true; do
  STATUS=$(curl -s -H "X-Api-Key: $SORTIQ_API_KEY" \
    "http://localhost:8060/api/v1/jobs/$JOB_ID" | \
    python3 -c "import sys,json; d=json.load(sys.stdin); print(d['status'], d['progress']['percent'],'%')")
  echo $STATUS
  echo "$STATUS" | grep -qE "completed|failed|cancelled" && break
  sleep 2
done
```

### 5 — Stream job progress with SSE

`GET /jobs/{job_id}/stream` returns `text/event-stream`. Each `data:` line is a
JSON `JobSummary`. The stream closes automatically when the job reaches
`completed`, `failed`, or `cancelled`.

```bash
curl -N -H "X-Api-Key: $SORTIQ_API_KEY" \
  http://localhost:8060/api/v1/jobs/$JOB_ID/stream
```

Example output:

```
data: {"job_id":"job_ab12","status":"running","progress":{"current":3,"total":10,"percent":30.0}}

data: {"job_id":"job_ab12","status":"completed","progress":{"current":10,"total":10,"percent":100.0}}
```

In a browser, use `EventSource` (note: headers cannot be set, so either leave
the API open or put the key in a same-origin proxy):

```javascript
const es = new EventSource(`/api/v1/jobs/${jobId}/stream`);
es.onmessage = (event) => {
  const job = JSON.parse(event.data);
  if (["completed", "failed", "cancelled"].includes(job.status)) es.close();
};
```

### 6 — Submit job with webhook callback

```bash
curl -X POST http://localhost:8060/api/v1/jobs \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{
    "files": ["/media/Downloads/"],
    "naming_scheme": "{n} ({y})",
    "output_dir": "/media/Movies",
    "webhook_url": "https://your-server.com/hooks/sortiq"
  }'
```

The webhook receives a `POST` with the full job summary JSON on completion (or failure).

### 7 — Create a watch folder

```bash
curl -X POST http://localhost:8060/api/v1/watchers \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{
    "directory": "/media/Downloads",
    "naming_scheme": "{n} ({y})",
    "output_dir": "/media/Movies",
    "operation": "move",
    "poll_interval_secs": 60,
    "auto_start": true
  }'
```

The watcher scans every `poll_interval_secs` seconds, skipping files still being downloaded (`.part`, `.crdownload`, etc.). New files are matched and renamed automatically; results appear in `GET /jobs`.

### 8 — Generate checksums for verification

```bash
curl -X POST http://localhost:8060/api/v1/media/checksum \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{
    "files": ["/media/Movies/Inception (2010)/Inception (2010).mkv"],
    "algorithm": "sha256",
    "save_sfv": true
  }'
```

### 9 — Library statistics

```bash
curl -X POST http://localhost:8060/api/v1/media/stats \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{"directory": "/media/Movies", "recursive": true}'
```

Returns total file count, total size in MB, and breakdowns by extension and resolution.

### 10 — Search for a title manually

```bash
curl -X POST http://localhost:8060/api/v1/media/search \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{"query": "The Dark Knight", "year": 2008, "type": "movie", "language": "en"}'
```

### 11 — Undo the last rename

```bash
curl -X POST http://localhost:8060/api/v1/history/undo \
  -H "X-Api-Key: $SORTIQ_API_KEY"
```

### 12 — Update settings at runtime

```bash
curl -X PATCH http://localhost:8060/api/v1/settings \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{
    "tmdb_api_key": "your_tmdb_key",
    "sonarr_url": "http://localhost:8989",
    "sonarr_key": "your_sonarr_key",
    "default_naming_scheme": "{n} ({y})"
  }'
```

Keys are persisted to `~/.sortiq/settings.json` and injected into the running process immediately — no restart required.

---

## Automation examples

### cron job — rename new downloads nightly

```bash
# /etc/cron.d/sortiq
0 2 * * * curl -s -X POST http://localhost:8060/api/v1/jobs \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: $SORTIQ_API_KEY" \
  -d '{"files":["/media/Downloads/"],"naming_scheme":"{n} ({y})","output_dir":"/media/Movies","operation":"move"}' \
  >> /var/log/sortiq.log 2>&1
```

### Python client

```python
import os
import requests

BASE = "http://localhost:8060/api/v1"
HEADERS = {"X-Api-Key": os.environ["SORTIQ_API_KEY"]}  # omit if auth is disabled

def rename_folder(path: str, scheme: str = "{n} ({y})", dry_run: bool = True):
    r = requests.post(f"{BASE}/media/rename", headers=HEADERS, json={
        "files": [path],
        "naming_scheme": scheme,
        "dry_run": dry_run,
    })
    r.raise_for_status()
    data = r.json()
    for result in data["results"]:
        status = "✓" if result["success"] else "✗"
        print(f"{status} {result['original']} → {result.get('destination','(no match)')}")
    print(f"\nRenamed: {data['renamed_count']}/{data['total']}")

rename_folder("/media/Downloads/Movies/", dry_run=True)
```

### Node.js client

```javascript
const BASE = "http://localhost:8060/api/v1";
const HEADERS = {
  "Content-Type": "application/json",
  ...(process.env.SORTIQ_API_KEY
    ? { "X-Api-Key": process.env.SORTIQ_API_KEY }
    : {}),
};

async function submitJob(filesOrDir, scheme = "{n} ({y})", outputDir = null) {
  const res = await fetch(`${BASE}/jobs`, {
    method: "POST",
    headers: HEADERS,
    body: JSON.stringify({
      files: [filesOrDir],
      naming_scheme: scheme,
      output_dir: outputDir,
      operation: "move",
    }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}: ${await res.text()}`);
  const job = await res.json();
  console.log(`Job submitted: ${job.job_id}`);
  return job.job_id;
}
```

---

## API-only Docker deployment

For headless server use without a GUI:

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

Or with compose — uncomment the `sortiq-api` service in `docker-compose.yml`.

**Filesystem access:** file-operation endpoints only accept paths under
`/media` and the container user's home by default. Set `SORTIQ_ALLOWED_ROOTS`
to a comma-separated list of absolute directories to change the allowed roots.
Paths outside the allowed roots return `403`.

---

## Error responses

All errors follow the standard FastAPI format:

```json
{"detail": "Human-readable error message"}
```

Common HTTP status codes:

- `201` — Created (new watcher or preset)
- `202` — Accepted (async batch job queued)
- `204` — Success, no content (delete operations)
- `400` — Bad request (e.g., tried to delete a built-in preset, invalid pattern)
- `401` — No API key configured, or the request did not supply one
- `403` — Invalid API key, or a path outside the allowed roots
- `404` — File, directory, job, watcher, or preset not found
- `422` — Validation error (check your request body against the schema)
- `500` — Internal error (usually a bad API key or network issue — check `/health`)
