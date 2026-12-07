#!/usr/bin/env bash
set -euo pipefail

root="$HOME/Desktop/med-agent_ws"
bin="$HOME/Desktop/llama.cpp-master-new/build/bin/llama-server"
qwen="$HOME/Desktop/models/Qwen3.5-4B-UD-Q4_K_XL/Qwen3.5-4B-UD-Q4_K_XL.gguf"
med="$HOME/Desktop/models/medgemma1.5-4B-IQ2_XXS/medgemma-1.5-4b-it-UD-IQ2_XXS.gguf"
mmproj="$HOME/Desktop/models/medgemma1.5-4B-IQ2_XXS/mmproj-BF16.gguf"
qwen_port=19106
vision_port=19107
run_dir="$(mktemp -d /tmp/med-agent-dual-model.XXXXXX)"
qwen_pid=""
vision_pid=""

cleanup() {
  status=$?
  trap - EXIT
  for pid in "$vision_pid" "$qwen_pid"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill -INT "$pid" 2>/dev/null || true
      for _ in {1..10}; do
        kill -0 "$pid" 2>/dev/null || break
        sleep 1
      done
      kill -TERM "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    fi
  done
  echo "PROBE_LOG_DIR=$run_dir"
  exit "$status"
}
trap cleanup EXIT

for port in "$qwen_port" "$vision_port"; do
  if ! python3 - "$port" <<'PY'
import socket
import sys
with socket.socket() as sock:
    sock.bind(("127.0.0.1", int(sys.argv[1])))
PY
  then
    echo "Probe port $port is occupied" >&2
    exit 2
  fi
done

"$bin" -m "$qwen" -ngl 99 -c 1024 -t 2 --parallel 1 --cache-ram 0 --host 127.0.0.1 \
  --port "$qwen_port" > "$run_dir/qwen.log" 2>&1 &
qwen_pid=$!

wait_ready() {
  port="$1"
  pid="$2"
  for _ in {1..90}; do
    if curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:$port/health" >/dev/null 2>&1; then
      return 0
    fi
    kill -0 "$pid" 2>/dev/null || return 1
    sleep 1
  done
  return 1
}

if ! wait_ready "$qwen_port" "$qwen_pid"; then
  tail -40 "$run_dir/qwen.log" >&2
  exit 1
fi

"$bin" -m "$med" --mmproj "$mmproj" -ngl 99 -c 1024 -t 2 \
  --parallel 1 --cache-ram 0 \
  --host 127.0.0.1 --port "$vision_port" > "$run_dir/vision.log" 2>&1 &
vision_pid=$!
if ! wait_ready "$vision_port" "$vision_pid"; then
  tail -40 "$run_dir/vision.log" >&2
  exit 1
fi

echo "DUAL_MODEL_READY_MEMORY"
free -m | head -3
ps -o pid,rss,args -p "$qwen_pid","$vision_pid"

"$root/med-agent/bin/python" - "$root" "$qwen_port" "$vision_port" <<'PY'
import base64
import json
from pathlib import Path
import sys
import time

import requests

root = Path(sys.argv[1])
qwen_port, vision_port = map(int, sys.argv[2:])
image = root / "test/skin_positive_public_demo.jpg"
started = time.monotonic()

def answer(port, messages, max_tokens, *, disable_thinking=False):
    payload = {"messages": messages, "max_tokens": max_tokens, "temperature": 0}
    if disable_thinking:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    response = requests.post(
        f"http://127.0.0.1:{port}/v1/chat/completions",
        json=payload,
        timeout=90,
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"] or ""

text = answer(qwen_port, [{"role": "user", "content": "请用中文回答：你好。"}],
              64, disable_thinking=True)
image_b64 = base64.b64encode(image.read_bytes()).decode("ascii")
vision = answer(vision_port, [{"role": "user", "content": [
    {"type": "text", "text": "请用一句话描述画面，不要诊断。"},
    {"type": "image_url", "image_url": {
        "url": f"data:image/jpeg;base64,{image_b64}"}},
]}], 80)
result = {
    "device": "192.168.0.100",
    "test": "concurrent Qwen text and MedGemma IQ2 multimodal inference",
    "qwen_port": qwen_port,
    "vision_port": vision_port,
    "text_answer_present": bool(text.strip()),
    "vision_answer_present": bool(vision.strip()),
    "text_answer_excerpt": text[:120],
    "vision_answer_excerpt": vision[:180],
    "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
    "scope": "One synthetic text turn and one public nonclinical image; feasibility only, no medical accuracy estimate",
}
result["passed"] = result["text_answer_present"] and result["vision_answer_present"]
path = root / "test/jetson_dual_model_probe_result.json"
path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("DUAL_MODEL_PROBE=" + json.dumps(result, ensure_ascii=True))
if not result["passed"]:
    raise SystemExit(1)
PY

free -m | head -2
ps -o pid,rss,args -p "$qwen_pid","$vision_pid"
