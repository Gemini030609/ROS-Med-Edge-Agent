#!/usr/bin/env bash
set -euo pipefail

server_bin="$HOME/Desktop/llama.cpp-master-new/build/bin/llama-server"
model="$HOME/Desktop/models/medgemma1.5-4B-IQ2_XXS/medgemma-1.5-4b-it-UD-IQ2_XXS.gguf"
endpoint="http://127.0.0.1:19099"

if curl -fsS -m 1 "$endpoint/health" >/dev/null 2>&1; then
  printf 'Isolated port 19099 is already in use\n' >&2
  exit 2
fi

"$server_bin" -m "$model" -ngl 99 -c 4096 -t 4 --host 127.0.0.1 --port 19099 \
  > llama-server.log 2>&1 &
server_pid=$!
trap 'kill "$server_pid" 2>/dev/null || true; wait "$server_pid" 2>/dev/null || true' EXIT

ready=0
for _ in $(seq 1 60); do
  if curl -fsS -m 1 "$endpoint/health" >/dev/null 2>&1; then
    ready=1
    break
  fi
  if ! kill -0 "$server_pid" 2>/dev/null; then
    break
  fi
  sleep 1
done
if [ "$ready" -ne 1 ]; then
  tail -30 llama-server.log >&2
  exit 1
fi

timeout 90s "$HOME/Desktop/med-agent_ws/med-agent/bin/python" jetson_agent_slow_smoke.py
