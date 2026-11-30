#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# SortIQ entrypoint
#
# Starts:  Xvfb  →  x11vnc  →  noVNC  →  FastAPI API  →  Qt GUI
#
# Access:
#   GUI:      http://localhost:6080/vnc.html?resize=scale&autoconnect=1
#   REST API: http://localhost:8060/docs
#
# Credentials
# -----------
# The container runs as the unprivileged user `sortiq` (HOME=/home/sortiq).
#
#   * The VNC server is password protected. On first start a random password
#     is generated, stored in ~/.vnc/passwd (mode 0600) and printed ONCE here.
#     Override with `-e VNC_PASSWORD=...`.
#
#   * REST authentication is ON by default. If neither SORTIQ_API_KEY nor a
#     stored key exists, a random key is generated, persisted to
#     ~/.sortiq/settings.json (mode 0600) and printed ONCE here.
#     Opt out only on a trusted network with `-e SORTIQ_AUTH_DISABLED=1`.
#
# Resolution control (set in docker run -e or docker-compose environment):
#   XVFB_RESOLUTION=1920x1080x24   (default: 1440x900x24)
#   XVFB_RESOLUTION=2560x1440x24   (for HiDPI displays)
#
# The GUI window automatically maximises to fill the virtual display,
# so just pick a resolution that matches your browser/monitor.
# ─────────────────────────────────────────────────────────────────────────────
set -e

HOME_DIR="${HOME:-/home/sortiq}"
SORTIQ_HOME="${HOME_DIR}/.sortiq"

DISPLAY_NUM=1
DISPLAY=":${DISPLAY_NUM}"
XAUTHORITY="${HOME_DIR}/.Xauthority"
export XAUTHORITY
RESOLUTION="${XVFB_RESOLUTION:-1440x900x24}"
VNC_PORT=5901
NOVNC_PORT=6080
API_PORT="${API_PORT:-8060}"
API_HOST="${API_HOST:-0.0.0.0}"

# Parse WxH from resolution string (strip colour depth)
RES_WH="${RESOLUTION%%x*}x$(echo "${RESOLUTION}" | cut -d'x' -f2)"
WIN_W=$(echo "${RESOLUTION}" | cut -d'x' -f1)
WIN_H=$(echo "${RESOLUTION}" | cut -d'x' -f2)

# ── Helpers ───────────────────────────────────────────────────────────────────
rand_hex() {   # rand_hex <bytes> -> hex string
    if command -v openssl &>/dev/null; then
        openssl rand -hex "$1"
    else
        python3 -c 'import secrets,sys; print(secrets.token_hex(int(sys.argv[1])))' "$1"
    fi
}

# Runtime directories must exist and be writable by the runtime user.
mkdir -p "${SORTIQ_HOME}" "${HOME_DIR}/.vnc" 2>/dev/null || true

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  SortIQ  |  Resolution: ${RESOLUTION}"
echo "  GUI:  http://localhost:${NOVNC_PORT}/vnc.html?resize=scale&autoconnect=1"
echo "  API:  http://localhost:${API_PORT}/docs"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# ── REST API key ─────────────────────────────────────────────────────────────
# Auth is enabled by default; the only way to disable it is an explicit opt-out.
AUTH_OFF=0
case "$(printf '%s' "${SORTIQ_AUTH_DISABLED:-}" | tr '[:upper:]' '[:lower:]')" in
    1|true|yes|on) AUTH_OFF=1 ;;
esac

if [ "${AUTH_OFF}" = "1" ]; then
    echo "  ⚠  SORTIQ_AUTH_DISABLED is set — the REST API is UNAUTHENTICATED."
    echo "     Only do this on a trusted, isolated network."
elif [ -n "${SORTIQ_API_KEY:-}" ]; then
    echo "  API key: using SORTIQ_API_KEY from the environment."
else
    STORED_KEY=$(python3 - <<'PY' 2>/dev/null || true
import json
from pathlib import Path
try:
    p = Path.home() / ".sortiq" / "settings.json"
    print((json.loads(p.read_text()).get("sortiq_api_key") or "").strip())
except Exception:
    print("")
PY
)
    if [ -n "${STORED_KEY}" ]; then
        export SORTIQ_API_KEY="${STORED_KEY}"
        echo "  API key: using the key stored in ~/.sortiq/settings.json."
    else
        SORTIQ_API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
        export SORTIQ_API_KEY
        python3 - "${SORTIQ_API_KEY}" <<'PY' || true
import json, os, sys, tempfile
from pathlib import Path

key = sys.argv[1]
path = Path.home() / ".sortiq" / "settings.json"
path.parent.mkdir(parents=True, exist_ok=True)
try:
    data = json.loads(path.read_text())
except Exception:
    data = {}
if not isinstance(data, dict):
    data = {}
data["sortiq_api_key"] = key
fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".settings-", suffix=".tmp")
with os.fdopen(fd, "w") as fh:
    json.dump(data, fh, indent=2)
os.chmod(tmp, 0o600)
os.replace(tmp, path)
PY
        echo "  ┌──────────────────────────────────────────────────────────┐"
        echo "  │  Generated REST API key (shown once, stored mode 0600):  │"
        echo "  │                                                          │"
        echo "  │  ${SORTIQ_API_KEY}"
        echo "  │                                                          │"
        echo "  │  Send it as:  X-Api-Key: <key>                           │"
        echo "  └──────────────────────────────────────────────────────────┘"
    fi
fi

# ── CLI passthrough ───────────────────────────────────────────────────────────
if [ "$1" = "cli" ]; then
    shift; exec python3 /app/cli.py "$@"
fi

# ── API-only mode ─────────────────────────────────────────────────────────────
if [ "$1" = "api" ]; then
    echo "[api] Starting FastAPI on ${API_HOST}:${API_PORT}..."
    cd /app && exec uvicorn api.app:app --host "${API_HOST}" --port "${API_PORT}"
fi

# ── 1. Start Xvfb ────────────────────────────────────────────────────────────
echo "[1/5] Xvfb on ${DISPLAY} (${RESOLUTION})..."
# An xauth cookie replaces `-ac` ("accept any client") — only clients presenting
# the cookie may talk to the display.
rm -f "${XAUTHORITY}"
xauth -f "${XAUTHORITY}" add "${DISPLAY}" . "$(rand_hex 16)"
chmod 600 "${XAUTHORITY}"
Xvfb "${DISPLAY}" -screen 0 "${RESOLUTION}" -auth "${XAUTHORITY}" \
     +extension GLX +render -noreset &
XVFB_PID=$!

for i in $(seq 1 30); do
    [ -f "/tmp/.X${DISPLAY_NUM}-lock" ] && echo "      Xvfb ready." && break
    sleep 0.3
done
export DISPLAY="${DISPLAY}"
# Fill background with app's dark colour so no grey/white bleed around window
command -v xsetroot &>/dev/null && xsetroot -solid "#0A0C12" 2>/dev/null || true

# ── 2. Start x11vnc ──────────────────────────────────────────────────────────
echo "[2/5] x11vnc on VNC port ${VNC_PORT}..."
VNC_PASSWD_FILE="${HOME_DIR}/.vnc/passwd"
if [ -n "${VNC_PASSWORD:-}" ]; then
    VNC_PASS="${VNC_PASSWORD}"
    VNC_GENERATED=0
else
    # 4 bytes -> 8 hex chars: x11vnc truncates VNC passwords to 8 characters,
    # so generating exactly 8 avoids printing a password that is silently cut.
    VNC_PASS="$(rand_hex 4)"
    VNC_GENERATED=1
fi
x11vnc -storepasswd "${VNC_PASS}" "${VNC_PASSWD_FILE}" >/dev/null 2>&1
chmod 600 "${VNC_PASSWD_FILE}"
if [ "${VNC_GENERATED}" = "1" ]; then
    echo "  ┌──────────────────────────────────────────────────────────┐"
    echo "  │  Generated VNC password (shown once, stored mode 0600):  │"
    echo "  │                                                          │"
    echo "  │  ${VNC_PASS}"
    echo "  │                                                          │"
    echo "  │  Override with:  -e VNC_PASSWORD=<password>              │"
    echo "  └──────────────────────────────────────────────────────────┘"
else
    echo "  VNC password: taken from VNC_PASSWORD."
fi

# -localhost keeps the raw VNC port on loopback; noVNC/websockify proxies it.
x11vnc -display "${DISPLAY}" -auth "${XAUTHORITY}" -rfbauth "${VNC_PASSWD_FILE}" \
       -forever -shared -localhost \
       -rfbport "${VNC_PORT}" -bg -quiet \
       -logfile /tmp/x11vnc.log 2>/dev/null || true
sleep 0.5

# ── 3. Start noVNC ───────────────────────────────────────────────────────────
echo "[3/5] noVNC on port ${NOVNC_PORT}..."
NOVNC_PATH=""
for p in /usr/share/novnc /usr/lib/novnc /opt/novnc; do
    [ -d "$p" ] && NOVNC_PATH="$p" && break
done
[ -z "$NOVNC_PATH" ] && echo "ERROR: noVNC not found" && exit 1

websockify --web "${NOVNC_PATH}" "${NOVNC_PORT}" "127.0.0.1:${VNC_PORT}" \
    &>/tmp/novnc.log &
sleep 0.5

# ── 4. Start FastAPI ─────────────────────────────────────────────────────────
echo "[4/5] FastAPI on ${API_HOST}:${API_PORT}..."
cd /app
python3 -m uvicorn api.app:app \
    --host "${API_HOST}" \
    --port "${API_PORT}" \
    --log-level info \
    >/tmp/api.log 2>&1 &
API_PID=$!

# Wait up to 10s for the API to come up
API_READY=0
for i in $(seq 1 20); do
    sleep 0.5
    if kill -0 "$API_PID" 2>/dev/null && grep -q "Application startup complete\|Uvicorn running" /tmp/api.log 2>/dev/null; then
        API_READY=1
        break
    fi
    # If process died, bail early
    if ! kill -0 "$API_PID" 2>/dev/null; then
        echo "  ✗ FastAPI failed to start. Log:"
        cat /tmp/api.log
        break
    fi
done
if [ "$API_READY" = "1" ]; then
    echo "      ✓ API ready — http://0.0.0.0:${API_PORT}/docs"
else
    echo "  ⚠ API may not be ready yet. Check /tmp/api.log if needed."
fi

# ── 5. Launch GUI (maximised to fill virtual display) ────────────────────────
echo "[5/5] Launching GUI (${WIN_W}x${WIN_H} maximised)..."
echo ""
echo "  ┌─────────────────────────────────────────────────────────┐"
echo "  │  Open in your browser (resize=scale fills the window):  │"
echo "  │  http://localhost:${NOVNC_PORT}/vnc.html?resize=scale&autoconnect=1  │"
echo "  │                                                         │"
echo "  │  API / Swagger:  http://<host-ip>:${API_PORT}/docs           │"
echo "  │  Media files:    /media                                 │"
echo "  │  Settings:       ${SORTIQ_HOME}"
echo "  └─────────────────────────────────────────────────────────┘"
echo ""

# Pass geometry to Qt so the window fills the virtual display exactly
# Disable DBus portal — no desktop session bus inside Docker/noVNC,
# so Qt's portal integration throws errors and can abort dialogs.
# Set DBus to an unreachable socket (empty string causes Qt to hang
# waiting indefinitely; an invalid path fails fast instead)
export DBUS_SESSION_BUS_ADDRESS="unix:path=/dev/null/nosuchsocket"
export QT_NO_GLIB=1
export NO_AT_BRIDGE=1
export GTK_USE_PORTAL=0
export GIO_USE_VFS=local
export GVFS_DISABLE_FUSE=1

SORTIQ_GEOMETRY="${WIN_W}x${WIN_H}" \
SORTIQ_MAXIMISE=1 \
RUNNING_IN_DOCKER=1 \
    python3 /app/main.py

EXIT_CODE=$?
kill $XVFB_PID $API_PID 2>/dev/null || true
exit $EXIT_CODE
