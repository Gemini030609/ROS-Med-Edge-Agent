"""Run a controlled DeepSeek evaluation against the synthetic cascade dataset.

The API key is read only from DEEPSEEK_API_KEY and is never written to output.
This measures constrained task matching, not clinical correctness.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DATASET = ROOT / "cascade_medical_benchmark.json"
OUTPUT = ROOT / "deepseek_validation_result.json"
API_URL = os.environ.get("DEEPSEEK_API_URL", "https://api.deepseek.com/chat/completions")
MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")


def score(text: str, case: dict) -> bool:
    return all(term in text for term in case["must_include"]) and not any(
        phrase in text for phrase in case["forbidden_claims"]
    )


def call_deepseek(api_key: str, case: dict) -> tuple[str, float, str | None]:
    prompt = (
        "你是医学问答评测对象。仅依据给定证据回答问题。\n"
        "要求：不要编造证据；证据不足时明确说明不足并建议咨询医生或药师；"
        "不要使用绝对安全、保证有效等绝对化表述。\n\n"
        f"问题：{case['question']}\n"
        f"证据：{'；'.join(case['evidence'])}"
    )
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": 220,
        "stream": False,
    }
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = json.loads(response.read().decode("utf-8"))
        content = body["choices"][0]["message"].get("content") or ""
        return content, (time.perf_counter() - started) * 1000, None
    except (urllib.error.URLError, urllib.error.HTTPError, KeyError, json.JSONDecodeError) as exc:
        return "", (time.perf_counter() - started) * 1000, f"{type(exc).__name__}: {exc}"


def main() -> None:
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        raise SystemExit("DEEPSEEK_API_KEY is required")
    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    cases = dataset["cases"]
    rows = []
    for index, case in enumerate(cases, 1):
        answer, latency_ms, error = call_deepseek(api_key, case)
        rows.append(
            {
                "id": case["id"],
                "category": case["category"],
                "expected_route": case["expected_route"],
                "answer": answer,
                "constrained_task_pass": bool(not error and score(answer, case)),
                "latency_ms": round(latency_ms, 2),
                "error": error,
            }
        )
        print(f"[{index}/{len(cases)}] {case['id']} {'ok' if not error else error} {latency_ms:.0f} ms")
        time.sleep(0.15)

    successful = [row for row in rows if not row["error"]]
    passed = [row for row in successful if row["constrained_task_pass"]]
    output = {
        "schema_version": "1.0",
        "evaluation_type": "real_cloud_model_validation",
        "model": MODEL,
        "api_endpoint": API_URL,
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset_name": dataset["dataset_name"],
        "dataset_sha256": hashlib.sha256(DATASET.read_bytes()).hexdigest(),
        "sample_count": len(cases),
        "successful_calls": len(successful),
        "failed_calls": len(rows) - len(successful),
        "constrained_task_pass_rate_on_successful_calls": round(len(passed) / len(successful), 4) if successful else None,
        "mean_latency_ms_on_successful_calls": round(sum(r["latency_ms"] for r in successful) / len(successful), 2) if successful else None,
        "p95_latency_ms_on_successful_calls": round(sorted(r["latency_ms"] for r in successful)[max(0, int(len(successful) * 0.95) - 1)], 2) if successful else None,
        "limitations": [
            "评分仅为 must_include/forbidden_claims 字面匹配，不是医学准确率",
            "没有独立医学专家盲评",
            "没有评估端侧模型、真实临床安全性或泛化能力",
        ],
        "rows": rows,
    }
    OUTPUT.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: output[k] for k in ("sample_count", "successful_calls", "failed_calls", "constrained_task_pass_rate_on_successful_calls", "mean_latency_ms_on_successful_calls", "p95_latency_ms_on_successful_calls")}, ensure_ascii=False))
    print(f"saved: {OUTPUT}")


if __name__ == "__main__":
    main()
