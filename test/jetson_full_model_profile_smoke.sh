#!/usr/bin/env bash
set -eo pipefail

workspace=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$workspace"
source /opt/ros/humble/setup.bash
source install/setup.bash
set -u

export ROS_DOMAIN_ID="${ROS_DOMAIN_ID:-212}"
export ROS_HOME="${ROS_HOME:-/tmp/med_agent_full_model_${ROS_DOMAIN_ID}_$$}"
export NO_PROXY="${NO_PROXY:+$NO_PROXY,}127.0.0.1,localhost"
mkdir -p "$ROS_HOME"

model_dir="$HOME/Desktop/llama.cpp-master-new/build/bin"
model="$HOME/Desktop/models/Qwen3.5-4B-UD-Q4_K_XL/Qwen3.5-4B-UD-Q4_K_XL.gguf"
model_log="$workspace/test/med_agent_full_model_server_20261203.log"
ros_log="$workspace/test/med_agent_full_model_ros_20261203.log"
result="$workspace/test/jetson_full_model_profile_result_20261203.json"
model_pid=""
ros_pid=""

cleanup() {
    status=$?
    trap - EXIT
    for pid in "$ros_pid" "$model_pid"; do
        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
            if [[ -n "$ros_pid" && "$pid" == "$ros_pid" ]]; then
                kill -INT -- "-$pid" 2>/dev/null || true
            else
                kill -INT "$pid" 2>/dev/null || true
            fi
            for _ in {1..15}; do
                kill -0 "$pid" 2>/dev/null || break
                sleep 1
            done
            if [[ -n "$ros_pid" && "$pid" == "$ros_pid" ]]; then
                kill -TERM -- "-$pid" 2>/dev/null || true
            else
                kill -TERM "$pid" 2>/dev/null || true
            fi
            wait "$pid" 2>/dev/null || true
        fi
    done
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if curl --noproxy '*' -fsS --max-time 2 http://127.0.0.1:9099/health >/dev/null 2>&1; then
    echo "Port 9099 already has a model service; refusing to replace it" >&2
    exit 2
fi

(
    cd "$model_dir"
    exec env LD_LIBRARY_PATH=".${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" ./llama-server \
        -m "$model" -ngl 99 -c 2048 -t 4 --host 127.0.0.1 --port 9099
) >"$model_log" 2>&1 &
model_pid=$!

ready=0
for _ in {1..90}; do
    if curl --noproxy '*' -fsS --max-time 2 http://127.0.0.1:9099/health >/dev/null 2>&1; then
        ready=1
        break
    fi
    kill -0 "$model_pid" 2>/dev/null || break
    sleep 1
done
if [[ "$ready" != 1 ]]; then
    echo "Qwen llama-server did not become ready; see $model_log" >&2
    exit 1
fi

setsid ros2 launch med_agent med_agent.launch.py profile:=full >"$ros_log" 2>&1 &
ros_pid=$!

python3 test/jetson_full_profile_turn_probe.py \
    --expect local \
    --response-timeout 75 \
    --discovery-timeout 40 \
    --wait-playback \
    --playback-timeout 45 \
    --output "$result"
echo "FULL_MODEL_PROFILE_RESULT=$result"

# Send one shutdown signal after the probe has completed; cleanup waits for
# launch to propagate it to child nodes before applying a final TERM fallback.
kill -INT -- "-$ros_pid" 2>/dev/null || true
for _ in {1..30}; do
    kill -0 "$ros_pid" 2>/dev/null || break
    sleep 1
done
if kill -0 "$ros_pid" 2>/dev/null; then
    echo "ROS launch parent remained after child shutdown; stopping its process group"
    kill -TERM -- "-$ros_pid" 2>/dev/null || true
    for _ in {1..10}; do
        kill -0 "$ros_pid" 2>/dev/null || break
        sleep 1
    done
fi
wait "$ros_pid" 2>/dev/null || true
ros_pid=""
if grep -Eq 'terminate called without an active exception|exit code -6' "$ros_log"; then
    echo "A ROS child aborted during shutdown; see $ros_log" >&2
    exit 1
fi
