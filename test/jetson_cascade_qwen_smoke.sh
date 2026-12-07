#!/usr/bin/env bash
set -eo pipefail

root="$HOME/Desktop/med-agent_ws"
server="$HOME/Desktop/llama.cpp-master-new/build/bin/llama-server"
model="$HOME/Desktop/models/Qwen3.5-4B-UD-Q4_K_XL/Qwen3.5-4B-UD-Q4_K_XL.gguf"
endpoint="http://127.0.0.1:19099"

source /opt/ros/humble/setup.bash
source "$root/install/setup.bash"
set -u
export ROS_DOMAIN_ID=193
export MED_AGENT_OFFLINE_HOST="$endpoint"

if curl -fsS -m 1 "$endpoint/health" >/dev/null 2>&1; then
  printf 'Isolated port 19099 is already in use\n' >&2
  exit 2
fi

"$server" -m "$model" -ngl 99 -c 4096 -t 4 --host 127.0.0.1 --port 19099 \
  > "$root/test/jetson_cascade_qwen_server.log" 2>&1 &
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
  tail -30 "$root/test/jetson_cascade_qwen_server.log" >&2
  exit 1
fi

cd "$root"
if [ "${1:-}" = "--stream-probe" ]; then
  timeout 90s med-agent/bin/python test/jetson_qwen_stream_probe.py
else
  timeout 150s med-agent/bin/python test/jetson_cascade_qwen_smoke.py "$@"
fi
