#!/usr/bin/env bash
set -eo pipefail

root="$HOME/Desktop/med-agent_ws"
server="$HOME/Desktop/llama.cpp-master-new/build/bin/llama-server"
model="$HOME/Desktop/models/medgemma1.5-4B-Q4_K_S/medgemma-1.5-4b-it-Q4_K_S.gguf"
mmproj="$HOME/Desktop/models/medgemma1.5-4B-Q4_K_S/mmproj-F16.gguf"
endpoint="http://127.0.0.1:19099"
result_tag="${VISION_RESULT_TAG:-}"
server_log="$root/test/jetson_live_vision_server${result_tag:+_$result_tag}.log"

source /opt/ros/humble/setup.bash
source "$root/install/setup.bash"
set -u
export ROS_DOMAIN_ID=190
export PYTHONPATH="$root/src/med_agent:${PYTHONPATH:-}"

if curl -fsS -m 1 "$endpoint/health" >/dev/null 2>&1; then
  printf 'Isolated port 19099 is already in use\n' >&2
  exit 2
fi

if [ "${MED_AGENT_TEST_ROUTER:-0}" = "1" ]; then
  MED_AGENT_PROFILE=vision PORT=19099 "$root/scripts/start_llama_server.sh" \
    --foreground > "$server_log" 2>&1 &
else
  "$server" -m "$model" --mmproj "$mmproj" -ngl 99 -c 4096 -t 4 \
    --host 127.0.0.1 --port 19099 > "$server_log" 2>&1 &
fi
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
  tail -30 "$server_log" >&2
  exit 1
fi

cd "$root"
timeout 115s med-agent/bin/python test/jetson_live_vision_smoke.py
