#!/usr/bin/env bash
# PC / WSL 宿主机开发模式 — 云端大模型，无语音/无本地 llama
#
# 功能: agent_node 双环 + Web 打字对话 + 路由/隐私/状态同步 + 大屏 kiosk
# 不需要: ASR/TTS、llama-server、Jetson、aarch64 venv
#
# 用法:
#   export DEEPSEEK_API_KEY=sk-...   # 或写入 .env
#   ./scripts/start_dev_mode.sh
#
# 浏览器:
#   http://127.0.0.1:8080/              控制端 (scene=home)
#   http://127.0.0.1:8080/kiosk?scene=clinic_kiosk   大屏只读

set -euo pipefail

WORKSPACE_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
INSTALL_SETUP="$WORKSPACE_ROOT/install/setup.bash"
HOST_CONFIG="$WORKSPACE_ROOT/src/med_agent/config/med_agent_host_dev.yaml"
PYTHON="${PYTHON:-python3}"

print_ok(){ printf "\e[32m[OK]\e[0m %s\n" "$1"; }
print_warn(){ printf "\e[33m[WARN]\e[0m %s\n" "$1"; }
print_info(){ printf "\e[34m[INFO]\e[0m %s\n" "$1"; }
print_err(){ printf "\e[31m[ERR]\e[0m %s\n" "$1"; }

echo "========================================="
echo "  Med-Agent 宿主机开发模式"
echo "========================================="

# Load .env if present
if [ -f "$WORKSPACE_ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$WORKSPACE_ROOT/.env"
  set +a
  print_ok "已加载 .env"
fi

# Never use aarch64 Jetson venv on x86 host
VENV_PY="$WORKSPACE_ROOT/med-agent/bin/python"
if [ -x "$VENV_PY" ]; then
  if ! "$VENV_PY" -c "import sys; sys.exit(0)" 2>/dev/null; then
    print_warn "跳过 aarch64 虚拟环境 med-agent/，使用系统 $PYTHON"
  fi
fi

export MED_AGENT_CONFIG="$HOST_CONFIG"
export ROS_HOME="${WORKSPACE_ROOT}/.ros"
export ROS_LOCALHOST_ONLY=1

print_info "检查 Python ($PYTHON)..."
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  print_err "未找到 python3"
  exit 1
fi

MISSING=()
for m in requests yaml openai flask flask_socketio; do
  if ! "$PYTHON" -c "import ${m//-/_}" 2>/dev/null; then
    MISSING+=("$m")
  fi
done
if [ "${#MISSING[@]}" -gt 0 ]; then
  print_warn "安装缺失依赖: ${MISSING[*]}"
  "$PYTHON" -m pip install -U pip
  "$PYTHON" -m pip install -U \
    requests pyyaml openai flask flask-socketio opencv-python-headless
fi
print_ok "Python 依赖就绪"

if [ -z "${DEEPSEEK_API_KEY:-}" ] && [ -z "${OPENAI_API_KEY:-}" ] && [ -z "${MED_AGENT_API_KEY:-}" ]; then
  print_warn "未设置 DEEPSEEK_API_KEY / OPENAI_API_KEY — 大模型调用会失败"
  print_info "可执行: cp .env.example .env  并填入 API Key"
fi

print_info "检查 ROS2..."
if [ ! -f "/opt/ros/humble/setup.bash" ]; then
  print_err "未找到 ROS2 Humble，请先安装"
  exit 1
fi
# shellcheck disable=SC1091
source /opt/ros/humble/setup.bash
print_ok "ROS2 Humble"

if [ ! -f "$INSTALL_SETUP" ]; then
  print_warn "工作空间未构建，正在 colcon build..."
  cd "$WORKSPACE_ROOT"
  colcon build --symlink-install --packages-select med_agent interfaces
fi
# shellcheck disable=SC1090
source "$INSTALL_SETUP"
print_ok "工作空间已加载"

if [ ! -f "$HOST_CONFIG" ]; then
  print_err "缺少配置: $HOST_CONFIG"
  exit 1
fi

print_info ""
print_info "启动参数:"
print_info "  配置: $HOST_CONFIG"
print_info "  LLM:  云端 (deepseek-chat 默认)"
print_info "  语音: 关闭"
print_info "  本地 llama: 不需要"
print_info "  Web:  http://127.0.0.1:8080"
print_info "  大屏: http://127.0.0.1:8080/kiosk?scene=clinic_kiosk"
print_info ""

exec ros2 launch med_agent med_agent_host.launch.py "config:=$HOST_CONFIG"
