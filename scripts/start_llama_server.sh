#!/usr/bin/env bash
# 启动 llama.cpp HTTP server（端侧 Agent 低显存默认）
#
# 环境变量：
#   LLAMA_REPO / LLAMA_MODEL / PORT / HOST
#   N_GPU_LAYERS   默认 99（Qwen 4B 在 Orin Nano 上实测约 5 秒就绪）；内存不足时可调低
#   CTX_SIZE       上下文，默认 2048（更省可用 1024）
#   BATCH_SIZE     默认 128
#   ENABLE_MMPROJ  1=加载视觉投影（皮肤多模态，明显更吃显存）；默认 0 纯文本 Agent
#   PARALLEL       并发槽，默认 1
#   LLAMA_THREADS  CPU 线程数，Orin Nano 绑核时默认 2（与 cores 4-5 对齐）
#   MED_AGENT_CPU_AFFINITY  默认绑到 cores 4-5；设 0 关闭
#
# 用法：
#   ./scripts/start_llama_server.sh
#   ENABLE_MMPROJ=1 ./scripts/start_llama_server.sh --foreground

set -euo pipefail
WORKSPACE_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV_ACT="$WORKSPACE_ROOT/med-agent/bin/activate"
LLAMA_REPO="${LLAMA_REPO:-/home/jetson/Desktop/llama.cpp-master-new}"
LLAMA_MODEL="${LLAMA_MODEL:-/home/jetson/Desktop/models/Qwen3.5-4B-UD-Q4_K_XL/Qwen3.5-4B-UD-Q4_K_XL.gguf}"
PORT="${PORT:-9099}"
HOST="${HOST:-127.0.0.1}"
N_GPU_LAYERS="${N_GPU_LAYERS:-99}"
CTX_SIZE="${CTX_SIZE:-2048}"
BATCH_SIZE="${BATCH_SIZE:-128}"
PARALLEL="${PARALLEL:-1}"
ENABLE_MMPROJ="${ENABLE_MMPROJ:-0}"
MODEL_ROUTER="${MED_AGENT_MODEL_ROUTER:-auto}"
if [ "$MODEL_ROUTER" = auto ]; then
  case "${MED_AGENT_PROFILE:-voice}" in
    vision|full) MODEL_ROUTER=1 ;;
    *) MODEL_ROUTER=0 ;;
  esac
fi
# Keep CPU helper threads on llama affinity cores (4-5), don't steal ASR cores
LLAMA_THREADS="${LLAMA_THREADS:-2}"
LOGDIR="$WORKSPACE_ROOT/log/llama_server"
BIN_PATH="$LLAMA_REPO/build/bin/llama-server"
AFFINITY_SH="$WORKSPACE_ROOT/scripts/with_affinity.sh"

mkdir -p "$LOGDIR"

if [ ! -f "$VENV_ACT" ]; then
  echo "虚拟环境未找到：$VENV_ACT" >&2
  exit 2
fi

# shellcheck disable=SC1090
source "$VENV_ACT"

echo "Using Python: $(which python)"
echo "LLAMA repo: $LLAMA_REPO"
if [ "$MODEL_ROUTER" = 1 ]; then
  echo "Model router: Qwen text + MedGemma vision, one model loaded at a time"
else
  echo "Model: $LLAMA_MODEL"
  echo "VRAM policy: n_gpu_layers=$N_GPU_LAYERS ctx=$CTX_SIZE batch=$BATCH_SIZE mmproj=$ENABLE_MMPROJ"
fi

if [ ! -x "$BIN_PATH" ]; then
  echo "找不到 llama-server 二进制：$BIN_PATH"
  echo "尝试通过 cmake 构建..."
  (cd "$LLAMA_REPO" && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release)
  cmake --build "$LLAMA_REPO/build" --config Release -t llama-server -j"$(nproc)"
fi

if [ ! -x "$BIN_PATH" ]; then
  echo "构建后仍未找到 llama-server：$BIN_PATH" >&2
  exit 3
fi

OUT_LOG="$LOGDIR/llama-server-$(date +%Y%m%d-%H%M%S).log"

if [ "$MODEL_ROUTER" = 1 ]; then
  PRESET="${MED_AGENT_ROUTER_PRESET:-$WORKSPACE_ROOT/src/med_agent/config/llama_router_models.ini}"
  if [ ! -f "$PRESET" ]; then
    echo "Model router preset missing: $PRESET" >&2
    exit 2
  fi
  CMD=("$BIN_PATH" --models-preset "$PRESET" --models-max 1
    --host "$HOST" --port "$PORT" --no-webui)
else
  CMD=(
    "$BIN_PATH"
    --model "$LLAMA_MODEL"
    --host "$HOST"
    --port "$PORT"
    --no-webui
    --n-gpu-layers "$N_GPU_LAYERS"
    --ctx-size "$CTX_SIZE"
    --batch-size "$BATCH_SIZE"
    --parallel "$PARALLEL"
    --threads "$LLAMA_THREADS"
  )
fi

# Optional soft-realtime: pin llama CPU workers away from ASR/TTS
if [ -x "$AFFINITY_SH" ] && [ "${MED_AGENT_CPU_AFFINITY:-1}" != "0" ]; then
  RUN=( "$AFFINITY_SH" llama )
else
  RUN=()
fi

if [ "$MODEL_ROUTER" = 1 ]; then
  echo "Router preset: $PRESET"
elif [ "$ENABLE_MMPROJ" = "1" ]; then
  MMPROJ_FILE="$(dirname "$LLAMA_MODEL")/mmproj-BF16.gguf"
  if [ ! -f "$MMPROJ_FILE" ]; then
    MMPROJ_FILE="$(dirname "$LLAMA_MODEL")/mmproj-F16.gguf"
  fi
  if [ -f "$MMPROJ_FILE" ]; then
    echo "启用多模态 mmproj（显存占用更高）: $MMPROJ_FILE"
    CMD+=(--mmproj "$MMPROJ_FILE")
  else
    echo "ENABLE_MMPROJ=1 但未找到 mmproj，回退纯文本" >&2
    CMD+=(--cache-type-k f8 --cache-type-v f8)
  fi
else
  # 纯文本 Agent：FP8 KV cache，显著降低显存
  echo "纯文本模式（省显存）。皮肤视觉请另开 ENABLE_MMPROJ=1 或云端多模态。"
  CMD+=(--cache-type-k f8 --cache-type-v f8)
fi

if [ "${1-}" = "--foreground" ]; then
  echo "运行（前台）: ${RUN[*]} ${CMD[*]}"
  exec "${RUN[@]}" "${CMD[@]}"
else
  echo "启动 llama-server → http://$HOST:$PORT ，日志: $OUT_LOG"
  nohup "${RUN[@]}" "${CMD[@]}" >"$OUT_LOG" 2>&1 &
  PID=$!
  echo "pid=$PID"
  if [ -n "${LLAMA_PID_FILE:-}" ]; then
    printf '%s\n' "$PID" > "$LLAMA_PID_FILE"
  fi

  for i in $(seq 1 30); do
    if command -v nc >/dev/null 2>&1; then
      if nc -z -w2 "$HOST" "$PORT" >/dev/null 2>&1; then
        echo "llama-server 已监听 $HOST:$PORT (pid=$PID)"
        exit 0
      fi
    else
      if curl -sS --connect-timeout 2 "http://$HOST:$PORT/" >/dev/null 2>&1; then
        echo "llama-server 已就绪 (pid=$PID)"
        exit 0
      fi
    fi
    sleep 1
  done

  echo "启动完成但端口未就绪，请查看日志: $OUT_LOG" >&2
  exit 4
fi
