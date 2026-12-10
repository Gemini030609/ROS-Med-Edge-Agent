#!/usr/bin/env bash
set -e
WS=/home/jetson/Desktop/med-agent_ws
source /opt/ros/humble/setup.bash
source "$WS/install/setup.bash"
export ROS_DOMAIN_ID=85
export MED_AGENT_TTS_PLAYER=true
BIN="$WS/install/med_agent_cpp/lib/med_agent_cpp/tts_cpp_node"
"$BIN" >/tmp/tts_cpp_smoke.log 2>&1 &
pid=$!
cleanup(){ kill "$pid" 2>/dev/null || true; }
trap cleanup EXIT
sleep 2
timeout 12 ros2 topic echo --once /tts_turn_playback_done std_msgs/msg/String >/tmp/tts_turn_done.json 2>&1 &
echo_pid=$!
sleep 1
ros2 topic pub --once /tts_sentence_input std_msgs/msg/String "{data: '__STREAM_START__:cpp-smoke'}" >/dev/null
ros2 topic pub --once /tts_sentence_input std_msgs/msg/String "{data: '合成语音流程测试'}" >/dev/null
ros2 topic pub --once /tts_sentence_input std_msgs/msg/String "{data: '__STREAM_END__:cpp-smoke'}" >/dev/null
wait "$echo_pid"
grep -q 'cpp-smoke' /tmp/tts_turn_done.json
grep -q 'done' /tmp/tts_turn_done.json
cat /tmp/tts_turn_done.json
cat /tmp/tts_cpp_smoke.log
