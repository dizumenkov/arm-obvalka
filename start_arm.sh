#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
PYTHON="$PWD/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
    echo "[ERROR] Virtual environment not found: $PYTHON" >&2
    echo "python3.12 -m venv .venv"
    echo ".venv/bin/python -m pip install -r requirements.txt"
    exit 1
fi
# Read the same .env defaults as run.py, without executing it as shell code.
PORT="$("$PYTHON" -c 'import os; from dotenv import load_dotenv; load_dotenv(".env"); p=int(os.getenv("ARM_PORT","8000")); assert 1 <= p <= 65535; print(p)')"
URL="http://127.0.0.1:$PORT"
export PYTHONUNBUFFERED=1 PYTHONWARNINGS=default
health() {
    "$PYTHON" -c 'import sys, urllib.request; r=urllib.request.urlopen(sys.argv[1]+"/api/health", timeout=2); sys.exit(0 if 200 <= r.status < 300 else 1)' "$URL" >/dev/null 2>&1
}
open_browser() {
    echo "ARM: $URL/"
    if [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]] && command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$URL/" >/dev/null 2>&1 &
    fi
}
if health; then
    echo "ARM service is already running."
    open_browser
    exit 0
fi
echo "Starting ARM service on $URL ..."
"$PYTHON" -u -W default run.py &
server_pid=$!
cleanup() {
    kill "$server_pid" 2>/dev/null || true
    wait "$server_pid" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
ready=0
for ((i=0; i<30; i++)); do
    if ! kill -0 "$server_pid" 2>/dev/null; then
        echo "[ERROR] ARM service exited during startup." >&2
        exit 1
    fi
    if health; then
        ready=1
        break
    fi
    sleep 1
done
if [[ "$ready" != 1 ]]; then
    echo "[ERROR] Service did not respond at $URL/api/health" >&2
    exit 1
fi
open_browser
echo "Press Ctrl+C to stop ARM."
wait "$server_pid"
