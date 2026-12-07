#!/usr/bin/env bash
# 一键检查 + 一键启动脚本
# 用法:
#  ./scripts/check_and_start.sh --check    # 仅检查环境
#  ./scripts/check_and_start.sh --start    # 检查通过后构建（如需）并启动 ros2 launch
#  ./scripts/check_and_start.sh --start --no-build  # 跳过构建
#  ./scripts/check_and_start.sh --start --profile full

set -u
WORKSPACE_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV_DIR="$WORKSPACE_ROOT/med-agent"
VENV_ACT="$VENV_DIR/bin/activate"
ROS_SETUP="/opt/ros/humble/setup.bash"
INSTALL_SETUP="$WORKSPACE_ROOT/install/setup.bash"
ROS_HOME="${ROS_HOME:-$WORKSPACE_ROOT/.ros}"
MED_AGENT_PROFILE="${MED_AGENT_PROFILE:-voice}"
COLCON_TRACE="${COLCON_TRACE:-}"
AMENT_TRACE_SETUP_FILES="${AMENT_TRACE_SETUP_FILES:-}"

print_ok(){ printf "\e[32m[OK]\e[0m %s\n" "$1"; }
print_warn(){ printf "\e[33m[WARN]\e[0m %s\n" "$1"; }
print_err(){ printf "\e[31m[ERR]\e[0m %s\n" "$1"; }

source_with_relaxed_nounset(){
  set +u
  # shellcheck disable=SC1090
  source "$1"
  set -u
}

cleanup_before_launch(){
  echo ""
  echo "=== Pre-launch memory status ==="
  free -h | grep -E "^Mem:|^Swap:" || true
  grep "^Cma" /proc/meminfo || true
  echo "==================================="
  echo ""
}

configure_usb_audio_input(){
  if ! command -v pactl >/dev/null 2>&1; then
    print_warn "pactl 不可用，跳过 PulseAudio 输入源配置"
    return 0
  fi

  local usb_source="alsa_input.usb-C-Media_Electronics_Inc._USB_Audio_Device-00.mono-fallback"
  if pactl list short sources 2>/dev/null | grep -q "$usb_source"; then
    pactl set-default-source "$usb_source" >/dev/null 2>&1 || true
    pactl set-source-mute "$usb_source" 0 >/dev/null 2>&1 || true
    print_ok "PulseAudio 默认输入已设置为 USB 麦克风"
  else
    print_warn "未检测到 USB 麦克风 source: $usb_source"
  fi
}

configure_usb_audio_output(){
  if ! command -v pactl >/dev/null 2>&1; then
    print_warn "pactl 不可用，跳过 PulseAudio 输出源配置"
    return 0
  fi

  local usb_sink="alsa_output.usb-C-Media_Electronics_Inc._USB_Audio_Device-00.analog-stereo"
  if pactl list short sinks 2>/dev/null | grep -q "$usb_sink"; then
    pactl set-default-sink "$usb_sink" >/dev/null 2>&1 || true
    pactl set-sink-mute "$usb_sink" 0 >/dev/null 2>&1 || true
    pactl set-sink-volume "$usb_sink" 50% >/dev/null 2>&1 || true
    print_ok "PulseAudio 默认输出已设置为 USB 声卡"
  else
    print_warn "未检测到 USB 声卡 sink: $usb_sink"
  fi
}

usage(){
  cat <<EOF
Usage: $0 [--check|--start] [--no-build] [--profile voice|vision|full]
  --check     仅检查虚拟环境、依赖与 llama-server 端口
  --start     先检查，检查通过则构建（若缺少）并运行 ros2 launch
  --no-build  与 --start 一起使用，跳过 colcon 构建
  --profile   ROS 和模型服务配置；默认 voice
EOF
  exit 1
}

if [ "$#" -eq 0 ]; then
  usage
fi

MODE=""
NO_BUILD=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --check) MODE=check; shift ;;
    --start) MODE=start; shift ;;
    --no-build) NO_BUILD=1; shift ;;
    --profile)
      if [ "$#" -lt 2 ]; then
        echo "--profile requires voice, vision, or full" >&2
        exit 2
      fi
      MED_AGENT_PROFILE="$2"
      shift 2
      ;;
    -h|--help) usage ;;
    *) echo "Unknown arg: $1"; usage ;;
  esac
done
case "$MED_AGENT_PROFILE" in
  voice|vision|full) export MED_AGENT_PROFILE ;;
  *) echo "MED_AGENT_PROFILE must be voice, vision, or full" >&2; exit 2 ;;
esac

run_python_check(){
  python - <<'PY'
import sys
missing=[]
for m in ("pymilvus","milvus_lite","pyaudio","webrtcvad","requests"):
    try:
        __import__(m)
    except Exception as e:
        missing.append((m,str(e)))
if missing:
    print('MISSING:'+','.join(x[0] for x in missing))
    sys.exit(2)
print('ALL_OK')
PY
}

verify_model_profile(){
  local reply
  reply=$(curl --noproxy '*' -fsS --max-time 5 \
    http://127.0.0.1:9099/v1/models) || return 1
  MODEL_IDS_JSON="$reply" python - "$MED_AGENT_PROFILE" <<'PY'
import json
import os
import sys

try:
    data = json.loads(os.environ["MODEL_IDS_JSON"])
    ids = [str(item.get("id", "")) for item in data.get("data", [])]
except (ValueError, AttributeError):
    sys.exit(1)
required = ["Qwen3.5-4B-UD-Q4_K_XL"]
if sys.argv[1] in ("vision", "full"):
    required.append("medgemma-vision")
missing = [name for name in required if not any(name in model for model in ids)]
if missing:
    print("Missing model IDs: " + ", ".join(missing))
    sys.exit(1)
print("Model IDs: " + ", ".join(ids))
PY
}

do_check(){
  ok=0
  echo "Workspace: $WORKSPACE_ROOT"
  if [ -f "$VENV_ACT" ]; then
    echo "Found venv: $VENV_DIR"
    source_with_relaxed_nounset "$VENV_ACT"
    print_ok "Activated virtualenv"
  else
    print_err "Virtualenv not found at $VENV_DIR. 请先运行: python3 -m venv med-agent && ..."
    return 2
  fi

  echo -n "Checking Python imports (pymilvus, milvus_lite, pyaudio, webrtcvad, requests)... "
  if run_python_check; then
    print_ok "Python deps ok"
  else
    print_err "部分 Python 依赖缺失或导入失败。可使用清华源安装:"
    echo "  source med-agent/bin/activate && python -m pip install -U -i https://pypi.tuna.tsinghua.edu.cn/simple pymilvus[milvus-lite] pyaudio webrtcvad requests"
    return 3
  fi

  echo -n "Checking llama-server port 9099... "
  if command -v nc >/dev/null 2>&1; then
    if nc -z -w2 localhost 9099 >/dev/null 2>&1; then
      print_ok "Port 9099 reachable"
      LLAMA_PORT_OK=1
    fi
  else
    # fallback to curl
    if command -v curl >/dev/null 2>&1; then
      if curl -s --connect-timeout 2 http://localhost:9099/ >/dev/null 2>&1; then
        print_ok "Port 9099 reachable (http)"
        LLAMA_PORT_OK=1
      fi
    fi
  fi

  if [ "${LLAMA_PORT_OK:-0}" -eq 0 ]; then
    print_warn "llama-server not running, auto-starting..."
    LLAMA_START_SCRIPT="$WORKSPACE_ROOT/scripts/start_llama_server.sh"
    if [ -x "$LLAMA_START_SCRIPT" ]; then
      bash "$LLAMA_START_SCRIPT"
      sleep 3
      print_ok "llama-server started"
    else
      print_err "Cannot find start_llama_server.sh"
      ok=1
    fi
  fi

  if ! verify_model_profile; then
    print_err "Port 9099 model service does not match profile $MED_AGENT_PROFILE"
    return 7
  fi

  echo -n "Checking ROS install/setup.bash... "
  if [ -f "$INSTALL_SETUP" ]; then
    print_ok "Found $INSTALL_SETUP"
  else
    print_warn "$INSTALL_SETUP 缺失 — 首次运行可能需要构建 (colcon build)"
    ok=1
  fi

  echo -n "ROS_HOME: "
  echo "$ROS_HOME"

  if [ $ok -eq 0 ]; then
    print_ok "基本检查通过"
    return 0
  else
    print_warn "检查有警告或缺失，请根据提示修复后重试"
    return 4
  fi
}

do_start(){
  # run check first
  do_check || {
    echo "检查未完全通过。使用 --start --no-build --force 跳过检查（不推荐）。"
    return 5
  }

  echo ""
  echo "启动流程:"
  echo "  1) ASR 监听麦克风输入"
  echo "  2) 检测到语音后继续等待 3 秒静默"
  echo "  3) ASR 转文字并发布到 LLM"
  echo "  4) LLM 生成回答并发送给 TTS"
  echo "  5) TTS 合成并播放语音"
  echo ""

  if [ $NO_BUILD -eq 0 ]; then
    if [ ! -f "$INSTALL_SETUP" ]; then
      echo "开始 colcon build （可能需要几分钟）..."
      source_with_relaxed_nounset "$ROS_SETUP"
      export ROS_HOME="$ROS_HOME"
      colcon build --symlink-install --packages-select med_agent_cpp med_agent || { print_err "colcon build 失败"; return 6; }
    else
      echo "已存在 install/setup.bash，跳过构建"
    fi
  else
    echo "跳过构建（--no-build）"
  fi

  if [ -f "$INSTALL_SETUP" ]; then
    # ensure env
    source_with_relaxed_nounset "$INSTALL_SETUP"
  else
    print_warn "$INSTALL_SETUP 仍然不存在，启动前请确认已构建"
  fi

  export ROS_HOME="$ROS_HOME"
  configure_usb_audio_input
  configure_usb_audio_output
  cleanup_before_launch
  echo "Launching: ros2 launch med_agent med_agent.launch.py profile:=$MED_AGENT_PROFILE"
  exec ros2 launch med_agent med_agent.launch.py profile:="$MED_AGENT_PROFILE"
}

case "$MODE" in
  check) do_check; exit $? ;;
  start) do_start; exit $? ;;
  *) usage ;;
esac
