#!/usr/bin/env bash
# Stop llama-server used by Med-Agent (default port 9099).
set -euo pipefail
PORT="${PORT:-9099}"
HOST="${HOST:-127.0.0.1}"

stopped=0
if command -v fuser >/dev/null 2>&1; then
  if fuser -n tcp "$PORT" >/dev/null 2>&1; then
    fuser -k -n tcp "$PORT" >/dev/null 2>&1 || true
    stopped=1
  fi
fi

if pgrep -f "llama-server.*--port[ =]${PORT}" >/dev/null 2>&1; then
  pkill -f "llama-server.*--port[ =]${PORT}" || true
  stopped=1
fi

sleep 0.3
if command -v nc >/dev/null 2>&1 && nc -z -w1 "$HOST" "$PORT" >/dev/null 2>&1; then
  echo "llama-server still listening on $HOST:$PORT" >&2
  exit 1
fi

echo "llama-server stopped (port $PORT)"
exit 0
