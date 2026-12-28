#!/usr/bin/env bash
# 一键启动端云协同医疗语音智能体（USB 音频 + WebRTC 回声消除 + llama-server + ROS2 全节点）
# 用法：
#   ./run.sh          # 默认 voice 模式（低显存语音 + Web/大屏）
#   ./run.sh vision   # + 皮肤拍照/视觉多模态
#   ./run.sh full     # 全部节点
set -eo pipefail

PROFILE="${1:-voice}"
case "$PROFILE" in
  voice|vision|full) ;;
  *) echo "用法: ./run.sh [voice|vision|full]" >&2; exit 2 ;;
esac

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

export MED_AGENT_WS="$SCRIPT_DIR"
export MED_AGENT_PROFILE="$PROFILE"
export ROS_HOME="${ROS_HOME:-$HOME/.ros}"
mkdir -p "$ROS_HOME"

# 1. 自动配置 USB 音频 + PulseAudio WebRTC 声学回声消除（AEC）
if command -v pactl >/dev/null 2>&1 && pactl info >/dev/null 2>&1; then
  USB_SRC=$(pactl list short sources | awk '$2 ~ /^alsa_input\.usb-/ {print $2; exit}')
  USB_SNK=$(pactl list short sinks   | awk '$2 ~ /^alsa_output\.usb-/ {print $2; exit}')
  if [ -n "$USB_SRC" ] && [ -n "$USB_SNK" ]; then
    if ! pactl list short sources | awk '{print $2}' | grep -qx "med_agent_aec_source"; then
      echo "[Audio] 启用 PulseAudio WebRTC 声学回声消除 (AEC)..."
      pactl load-module module-echo-cancel \
        use_master_format=1 \
        aec_method=webrtc \
        aec_args="analog_gain_control=0 digital_gain_control=1 noise_suppression=1" \
        source_master="$USB_SRC" \
        sink_master="$USB_SNK" \
        source_name=med_agent_aec_source \
        sink_name=med_agent_aec_sink >/dev/null 2>&1 || true
    fi
    if pactl list short sources | awk '{print $2}' | grep -qx "med_agent_aec_source"; then
      pactl set-default-source med_agent_aec_source 2>/dev/null || true
      pactl set-default-sink   med_agent_aec_sink   2>/dev/null || true
      echo "[Audio] 已切换至 WebRTC AEC 虚拟设备 (source=med_agent_aec_source, sink=med_agent_aec_sink)"
    else
      pactl set-default-source "$USB_SRC" 2>/dev/null || true
      pactl set-default-sink   "$USB_SNK" 2>/dev/null || true
      echo "[Audio] 已切换至 USB 音频设备 ($USB_SRC / $USB_SNK)"
    fi
  fi
fi

# 2. 按需启动 llama-server（如果 9099 已经就绪则直接复用）
HEALTH=$(curl -sS --connect-timeout 1 -o /dev/null -w '%{http_code}' http://127.0.0.1:9099/health 2>/dev/null || true)
if [ "$HEALTH" = "200" ]; then
  echo "[LLM] llama-server 已在 127.0.0.1:9099 就绪，直接复用。"
else
  echo "[LLM] 正在启动本地 llama-server (profile=$PROFILE)..."
  ./scripts/start_llama_server.sh
fi

# 3. 加载 ROS 2 环境与 .env（云端 DeepSeek 密钥）
source /opt/ros/humble/setup.bash
source "$SCRIPT_DIR/install/setup.bash"
if [ -f "$SCRIPT_DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$SCRIPT_DIR/.env"
  set +a
fi

LAN_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
LAN_IP="${LAN_IP:-127.0.0.1}"
echo "============================================================"
echo "  端云协同医疗语音智能体 启动中 (profile=$PROFILE)"
echo "  Web 控制端: http://${LAN_IP}:8080/"
echo "  关联大屏端: http://${LAN_IP}:8080/kiosk?scene=home_care"
echo "  语音唤醒词: 你好你好 / 您好您好 + 指令"
echo "============================================================"

exec ros2 launch med_agent med_agent.launch.py profile:="$PROFILE"
