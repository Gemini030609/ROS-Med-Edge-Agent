#!/usr/bin/env bash
# Lightweight CPU affinity + nice wrapper for Jetson Orin Nano.
#
# Usage:
#   ./scripts/with_affinity.sh <role> <command> [args...]
#   MED_AGENT_CPU_AFFINITY=0 ./scripts/with_affinity.sh asr ...   # disable
#
# Roles: asr | tts | agent | web | llama | vision | rag | default
#
# Orin Nano (6 cores 0-5) soft-realtime map — isolates listen/speak from LLM CPU:
#   asr     0-1  (麦克风/VAD/识别，优先低抖动)
#   tts     2    (播报，避免和 ASR 抢同一核)
#   agent   3    (小脑编排，轻量)
#   web     3    (与 agent 共享)
#   llama   4-5  (llama-server CPU 侧 / 批处理)
#   vision  4    (拍照/桥接，与 llama 错峰)
#   rag     5    (后台索引，最低优先级)
#
# 说明：LLM 主要吃 GPU/统一内存；绑核改善的是「边听边想」时的音频卡顿，
# 不是把推理本身变快。不要用 isolcpus 除非你很清楚副作用。

set -euo pipefail

ROLE="${1:-default}"
shift || true

if [ "${MED_AGENT_CPU_AFFINITY:-1}" = "0" ] || [ "${MED_AGENT_CPU_AFFINITY:-1}" = "false" ]; then
  exec "$@"
fi

if ! command -v taskset >/dev/null 2>&1; then
  echo "[affinity] taskset not found, running unbound: $*" >&2
  exec "$@"
fi

NPROC="$(nproc 2>/dev/null || echo 6)"

# Scale map for 4-core / 6-core / 8+ cores
if [ "$NPROC" -le 4 ]; then
  case "$ROLE" in
    asr)     CORES="0";   NICE=-5 ;;
    tts)     CORES="1";   NICE=-5 ;;
    agent)   CORES="2";   NICE=0 ;;
    web)     CORES="2";   NICE=5 ;;
    llama)   CORES="3";   NICE=5 ;;
    vision)  CORES="3";   NICE=5 ;;
    rag)     CORES="3";   NICE=10 ;;
    *)       CORES="0-$((NPROC-1))"; NICE=0 ;;
  esac
elif [ "$NPROC" -le 6 ]; then
  case "$ROLE" in
    asr)     CORES="0-1"; NICE=-5 ;;
    tts)     CORES="2";   NICE=-5 ;;
    agent)   CORES="3";   NICE=0 ;;
    web)     CORES="3";   NICE=5 ;;
    llama)   CORES="4-5"; NICE=5 ;;
    vision)  CORES="4";   NICE=5 ;;
    rag)     CORES="5";   NICE=10 ;;
    *)       CORES="0-5"; NICE=0 ;;
  esac
else
  # Orin NX / AGX etc.
  case "$ROLE" in
    asr)     CORES="0-1"; NICE=-5 ;;
    tts)     CORES="2";   NICE=-5 ;;
    agent)   CORES="3";   NICE=0 ;;
    web)     CORES="3";   NICE=5 ;;
    llama)   CORES="4-7"; NICE=5 ;;
    vision)  CORES="4-5"; NICE=5 ;;
    rag)     CORES="6-7"; NICE=10 ;;
    *)       CORES="0-$((NPROC-1))"; NICE=0 ;;
  esac
fi

# Allow override: MED_AGENT_AFFINITY_asr=0-1  (also set by launch from orin_runtime.yaml)
OVERRIDE_VAR="MED_AGENT_AFFINITY_${ROLE}"
if [ -n "${!OVERRIDE_VAR:-}" ]; then
  CORES="${!OVERRIDE_VAR}"
fi

NICE_OVERRIDE_VAR="MED_AGENT_NICE_${ROLE}"
if [ -n "${!NICE_OVERRIDE_VAR:-}" ]; then
  NICE="${!NICE_OVERRIDE_VAR}"
fi

echo "[affinity] role=$ROLE cores=$CORES nice=$NICE nproc=$NPROC → $*" >&2

# nice may need CAP_SYS_NICE; taskset alone is enough for soft isolation
if nice -n "$NICE" true >/dev/null 2>&1; then
  exec nice -n "$NICE" taskset -c "$CORES" "$@"
fi
exec taskset -c "$CORES" "$@"
