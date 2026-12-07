#!/usr/bin/env bash
set -eo pipefail

root="$HOME/Desktop/med-agent_ws"
server="$HOME/Desktop/llama.cpp-master-new/build/bin/llama-server"
model="${MEDGEMMA_MODEL:-$HOME/Desktop/models/medgemma1.5-4B-IQ2_XXS/medgemma-1.5-4b-it-UD-IQ2_XXS.gguf}"
mmproj="${MEDGEMMA_MMPROJ:-$HOME/Desktop/models/medgemma1.5-4B-IQ2_XXS/mmproj-BF16.gguf}"
result_tag="${MEDGEMMA_RESULT_TAG:-}"
text_result="$root/test/jetson_medgemma_shared_service_text${result_tag:+_$result_tag}_result.json"
vision_result="$root/test/jetson_medgemma_shared_service_vision${result_tag:+_$result_tag}_result.json"
port=9099
profile="${MED_AGENT_TEST_PROFILE:-vision}"
export ROS_DOMAIN_ID=224
export ROS_HOME="$(mktemp -d /tmp/med-agent-medgemma-ros.XXXXXX)"
export MED_AGENT_CPU_AFFINITY=0
logdir="$(mktemp -d /tmp/med-agent-medgemma.XXXXXX)"
server_pid=""
ros_pid=""

cleanup() {
  status=$?
  trap - EXIT
  for pid in "$ros_pid" "$server_pid"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      if [[ "$pid" == "$ros_pid" ]]; then
        kill -INT -- "-$pid" 2>/dev/null || true
      else
        kill -INT "$pid" 2>/dev/null || true
      fi
      for _ in {1..20}; do
        kill -0 "$pid" 2>/dev/null || break
        sleep 1
      done
      if kill -0 "$pid" 2>/dev/null; then
        if [[ "$pid" == "$ros_pid" ]]; then
          kill -TERM -- "-$pid" 2>/dev/null || true
        else
          kill -TERM "$pid" 2>/dev/null || true
        fi
      fi
      wait "$pid" 2>/dev/null || true
    fi
  done
  echo "PROFILE_LOG_DIR=$logdir"
  echo "PROFILE_ROS_HOME=$ROS_HOME"
  exit "$status"
}
trap cleanup EXIT

if curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:$port/health" >/dev/null 2>&1; then
  echo "Port $port is already occupied" >&2
  exit 2
fi

source /opt/ros/humble/setup.bash
source "$root/install/setup.bash"
set -u

if [[ "${MED_AGENT_TEST_ROUTER:-0}" == 1 ]]; then
  MED_AGENT_PROFILE="$profile" "$root/scripts/start_llama_server.sh" --foreground \
    > "$logdir/llama-server.log" 2>&1 &
else
  "$server" -m "$model" --mmproj "$mmproj" -ngl 99 -c 2048 -t 2 \
    --parallel 1 --cache-ram 0 --host 127.0.0.1 --port "$port" \
    > "$logdir/llama-server.log" 2>&1 &
fi
server_pid=$!
ready=0
for _ in {1..90}; do
  if curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:$port/health" >/dev/null 2>&1; then
    ready=1
    break
  fi
  kill -0 "$server_pid" 2>/dev/null || break
  sleep 1
done
if [[ "$ready" != 1 ]]; then
  tail -50 "$logdir/llama-server.log" >&2
  exit 1
fi

setsid ros2 launch med_agent med_agent.launch.py \
  profile:="$profile" cpu_affinity:=false > "$logdir/ros-launch.log" 2>&1 &
ros_pid=$!

if [[ "${SKIP_TEXT_PROBE:-0}" != 1 ]]; then
  "$root/med-agent/bin/python" "$root/test/jetson_full_profile_turn_probe.py" \
    --expect local --response-timeout 110 --discovery-timeout 45 \
    --wait-playback --playback-timeout 75 \
    --output "$text_result"
fi

"$root/med-agent/bin/python" "$root/test/jetson_full_profile_vision_probe.py" \
  --output "$vision_result"

echo "MEDGEMMA_SHARED_SERVICE_TEXT=$text_result"
echo "MEDGEMMA_SHARED_SERVICE_VISION=$vision_result"
