#!/bin/bash
set -eo pipefail

echo "========================================="
echo "  Med-Agent Workspace Build & Run Script"
echo "========================================="

if [ "${RUN_MED_AGENT:-0}" = "1" ]; then
	case "${MED_AGENT_PROFILE:-voice}" in
		voice|vision|full) ;;
		*) echo "MED_AGENT_PROFILE must be voice, vision, or full" >&2; exit 2 ;;
	esac
fi

cd /home/jetson/Desktop/med-agent_ws

if [ -f /home/jetson/Desktop/med-agent_ws/med-agent/bin/activate ]; then
	echo "Activating Python venv: med-agent"
	source /home/jetson/Desktop/med-agent_ws/med-agent/bin/activate
else
	echo "Warning: Python venv not found at /home/jetson/Desktop/med-agent_ws/med-agent"
fi

echo ""
echo "Setting up USB audio device..."
if pactl info >/dev/null 2>&1; then
	# Jetson images often expose onboard analog audio and no USB card. Select
	# the first active PulseAudio devices instead of assuming hw:2,0.
	input_source=$(pactl list short sources | awk '$2 ~ /^alsa_input\./ {print $2; exit}')
	output_sink=$(pactl list short sinks | awk '$2 ~ /^alsa_output\./ {print $2; exit}')
	if [ -n "$input_source" ]; then
		echo "Using input source: $input_source"
		pactl set-default-source "$input_source" 2>/dev/null || true
	else
		echo "No PulseAudio input source detected; ASR will report the hardware state."
	fi
	if [ -n "$output_sink" ]; then
		echo "Using output sink: $output_sink"
		pactl set-default-sink "$output_sink" 2>/dev/null || true
	else
		echo "No PulseAudio output sink detected; TTS synthesis remains available."
	fi
else
	echo "PulseAudio is unavailable; continuing with PortAudio/ALSA defaults."
fi

echo ""
echo "Sourcing ROS2 environment..."
source /opt/ros/humble/setup.bash

echo "Building workspace..."
colcon build --symlink-install

echo "Sourcing workspace..."
source install/setup.bash

export ROS_HOME="${ROS_HOME:-$HOME/.ros}"
mkdir -p "$ROS_HOME"

echo ""
echo "========================================="
echo "  LLM Mode Configuration"
echo "========================================="
echo "  Edit src/med_agent/config/med_agent_config.yaml to switch:"
echo ""
echo "  OFFLINE (default): llama-server"
echo "    llm_mode: offline"
echo "    offline:"
echo "      platform: llama_server"
echo "      host: http://localhost:9099"
echo "      model: Qwen3.5-4B-UD-Q4_K_XL"
echo ""
echo "  ONLINE: DeepSeek API"
echo "    llm_mode: online"
echo "    online:"
echo "      platform: deepseek"
echo "      api_key: set DEEPSEEK_API_KEY in the process environment"
echo "      base_url: https://api.deepseek.com/v1"
echo "      model: deepseek-chat"
echo ""

echo "========================================="
echo "  Step 1 (OFFLINE mode only): Start llama-server"
echo "========================================="
echo "  cd /home/jetson/Desktop/llama.cpp-master-new"
echo '  ./build/bin/llama-server \'
echo '    -m /home/jetson/Desktop/models/Qwen3.5-4B-UD-Q4_K_XL/Qwen3.5-4B-UD-Q4_K_XL.gguf \'
echo '    --port 9099 \'
echo '    -c 4096 \'
echo "    --host 127.0.0.1"
echo ""
echo "  Wait until you see: 'llama server listening at http://127.0.0.1:9099'"
echo "  For vision, use MedGemma Q4 with its mmproj instead of the text-only Qwen server."
echo ""

echo "========================================="
echo "  Step 2: Launch ROS2 nodes (in another terminal)"
echo "========================================="
echo "  cd /home/jetson/Desktop/med-agent_ws"
echo "  source /opt/ros/humble/setup.bash"
echo "  source install/setup.bash"
echo "  export ROS_HOME=$HOME/.ros"
echo "  ros2 launch med_agent med_agent.launch.py"
echo ""

echo "========================================="
echo "  Available ROS2 Nodes:"
echo "========================================="
echo "  - asr_node    : Speech Recognition (ASR)"
echo "  - llm_node    : Large Language Model"
echo "  - tts_node    : Text-to-Speech (TTS)"
echo ""
echo "========================================="
echo "  ROS2 Topics:"
echo "========================================="
echo "  - /asr_result      : ASR recognition result"
echo "  - /tts_text_input  : Text input for TTS"
echo "  - /text_response   : LLM text response"
echo ""
echo "========================================="
echo "  Voice Interaction:"
echo "========================================="
echo "  Just speak to the USB module, the system will:"
echo "  1. Listen and recognize your speech"
echo "  2. Send text to LLM (online or offline)"
echo "  3. Speak the response through the USB speaker"
echo ""

if [ "${RUN_MED_AGENT:-0}" = "1" ]; then
	 if [ "${MED_AGENT_DEEPSEEK_RELAY:-0}" = "1" ]; then
		 export HTTPS_PROXY="http://127.0.0.1:19098"
		 export HTTP_PROXY="$HTTPS_PROXY"
		 export NO_PROXY="${NO_PROXY:+$NO_PROXY,}127.0.0.1,localhost"
		 export https_proxy="$HTTPS_PROXY"
		 export http_proxy="$HTTP_PROXY"
		 export no_proxy="$NO_PROXY"
		 if [ -z "${DEEPSEEK_API_KEY:-}" ]; then
			 if [ ! -t 0 ]; then
				 echo "DEEPSEEK_API_KEY is required for relay mode" >&2
				 exit 2
			 fi
			 read -r -s -p "DeepSeek API key: " DEEPSEEK_API_KEY
			 echo
			 export DEEPSEEK_API_KEY
		 fi
		 relay_status=$(curl -sS --max-time 12 -o /dev/null -w '%{http_code}' \
			 -x "$HTTPS_PROXY" https://api.deepseek.com/v1/models) || {
			 echo "DeepSeek relay is unavailable" >&2
			 exit 2
		 }
		 if [ "$relay_status" != "401" ]; then
			 echo "DeepSeek relay check failed (HTTP $relay_status)" >&2
			 exit 2
		 fi
		 echo "DeepSeek relay is reachable; cloud routing can use measured network quality."
	 fi
	 echo "Starting ROS2 ${MED_AGENT_PROFILE:-voice} profile..."
	 exec ros2 launch med_agent med_agent.launch.py profile:="${MED_AGENT_PROFILE:-voice}"
fi

echo "Set RUN_MED_AGENT=1 to launch the voice profile after setup."
