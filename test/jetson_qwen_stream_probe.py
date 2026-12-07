"""Measure first-token and full-response latency from local Qwen streaming."""

import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.large_model_interface import ModelInterface


def main():
    model = ModelInterface()
    if not model.switch_execution_target("local"):
        raise RuntimeError("local Qwen client unavailable")
    messages = [
        {"role": "system", "content": "简短、清楚地回答健康科普问题。"},
        {"role": "user", "content": "请用两句话介绍睡眠卫生。"},
    ]
    started = time.monotonic()
    first_ms = None
    chunks = []
    for token in model.chat_completion_stream(messages, max_tokens=96):
        if first_ms is None:
            first_ms = round((time.monotonic() - started) * 1000, 2)
        chunks.append(token)
    total_ms = round((time.monotonic() - started) * 1000, 2)
    text = "".join(chunks)
    result = {
        "device": "192.168.0.100",
        "backend": "Qwen3.5-4B-UD-Q4_K_XL via llama-server",
        "first_token_ms": first_ms,
        "full_response_ms": total_ms,
        "chunk_count": len(chunks),
        "response_excerpt": text[:200],
        "passed": bool(text and len(chunks) > 1 and first_ms is not None and first_ms < total_ms),
        "scope": "Direct model streaming API; ROS confidence and speech gates not included",
    }
    Path(__file__).with_name("jetson_qwen_stream_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("QWEN_STREAM_RESULT=" + json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
