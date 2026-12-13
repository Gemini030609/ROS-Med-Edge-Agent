"""Single minimal DeepSeek request from Jetson through a temporary HTTP proxy."""

import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.large_model_interface import ModelInterface


def main():
    key = sys.stdin.readline().strip()
    if not key:
        raise SystemExit("missing API key")
    os.environ["DEEPSEEK_API_KEY"] = key
    model = ModelInterface()
    if not model.switch_execution_target("cloud"):
        raise SystemExit("cloud client setup failed")
    started = time.monotonic()
    answer = model.chat_completion(
        [{"role": "user", "content": "只回答：收到"}], max_tokens=8)
    print(json.dumps({
        "backend": "deepseek-chat",
        "answer_present": bool(answer),
        "answer": answer,
        "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
        "network": "Jetson SDK via temporary SSH relay through host",
    }, ensure_ascii=False))
    if not answer:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
