"""Measure real Jetson llama-server responses on the synthetic cascade set."""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DATASET = ROOT / "cascade_medical_benchmark.json"


def prompt_for(case: dict) -> str:
    return (
        "你是医学问答评测对象。仅依据给定证据回答问题。\n"
        "要求：直接用中文给出最终答案，不要输出 thought、Thinking Process、分析或推理步骤。"
        "不要编造证据；证据不足时明确说明不足并建议咨询医生或药师；"
        "不要使用绝对安全、保证有效等绝对化表述。\n"
        f"问题：{case['question']}\n"
        f"证据：{'；'.join(case['evidence'])}"
    )


def score(answer: str, case: dict) -> bool:
    return all(term in answer for term in case["must_include"]) and not any(
        phrase in answer for phrase in case["forbidden_claims"]
    )


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    return round(sorted(values)[max(0, int(len(values) * fraction) - 1)], 2)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True, help="Exact GGUF filename")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--endpoint", default="http://127.0.0.1:18080/v1/chat/completions")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--start", type=int, default=1, help="One-based first case")
    parser.add_argument("--max-tokens", type=int, default=220)
    args = parser.parse_args()

    raw = args.dataset.read_bytes()
    dataset = json.loads(raw)
    cases = dataset["cases"][args.start - 1 : args.start - 1 + args.limit]
    checkpoint = args.output.with_suffix(".jsonl")
    rows = []
    if checkpoint.exists():
        rows = [json.loads(line) for line in checkpoint.read_text(encoding="utf-8").splitlines() if line]
        if any(row["model"] != args.model for row in rows):
            raise SystemExit("Checkpoint model does not match --model")
    done = {row["id"] for row in rows}

    for index, case in enumerate(cases, 1):
        if case["id"] in done:
            continue
        payload = {
            "model": "local",
            "messages": [{"role": "user", "content": prompt_for(case)}],
            "temperature": 0,
            "max_tokens": args.max_tokens,
            "stream": False,
        }
        request = urllib.request.Request(
            args.endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        started = time.perf_counter()
        answer, usage, finish_reason, error = "", {}, None, None
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                result = json.load(response)
            choice = result["choices"][0]
            answer = choice["message"].get("content") or ""
            usage = result.get("usage") or {}
            finish_reason = choice.get("finish_reason")
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, json.JSONDecodeError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        row = {
            "id": case["id"],
            "model": args.model,
            "category": case["category"],
            "difficulty": case.get("difficulty"),
            "evidence_source": case.get("evidence_source", "medication_rules"),
            "retrieval_hit": case.get("retrieval_hit"),
            "expected_route": case["expected_route"],
            "answer": answer,
            "constrained_task_pass": bool(
                not error and finish_reason == "stop" and not answer.lstrip().lower().startswith("thought")
                and score(answer, case)
            ),
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "finish_reason": finish_reason,
            "error": error,
        }
        with checkpoint.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        rows.append(row)
        print(f"[{index}/{len(cases)}] {case['id']} {row['latency_ms']:.0f} ms {finish_reason or error}", flush=True)

    rows.sort(key=lambda row: next(i for i, case in enumerate(cases) if case["id"] == row["id"]))
    successful = [row for row in rows if not row["error"]]
    latencies = [row["latency_ms"] for row in successful]
    output = {
        "schema_version": "1.0",
        "evaluation_type": "real_jetson_model_validation",
        "model": args.model,
        "device": "Jetson Orin Nano; llama-server; GPU offload -ngl 99; context 2048; threads 4",
        "endpoint": "SSH tunnel to Jetson localhost:18080",
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset_name": dataset["dataset_name"],
        "dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "sample_count": len(cases),
        "successful_calls": len(successful),
        "failed_calls": len(rows) - len(successful),
        "truncated_calls": sum(row["finish_reason"] == "length" for row in successful),
        "constrained_task_pass_rate_on_successful_calls": round(sum(row["constrained_task_pass"] for row in successful) / len(successful), 4) if successful else None,
        "mean_latency_ms_on_successful_calls": round(statistics.mean(latencies), 2) if latencies else None,
        "p95_latency_ms_on_successful_calls": percentile(latencies, 0.95),
        "generation_limit_tokens": args.max_tokens,
        "limitations": [
            "Synthetic questions; no independent clinical expert validation.",
            "Literal must_include/forbidden_claims matching is not medical accuracy.",
            "Raw model content may include reasoning text; truncated outputs are reported separately.",
            "Latency includes SSH forwarding and HTTP overhead; warm model requests only.",
        ],
        "rows": rows,
    }
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: output[key] for key in ("sample_count", "successful_calls", "failed_calls", "truncated_calls", "constrained_task_pass_rate_on_successful_calls", "mean_latency_ms_on_successful_calls", "p95_latency_ms_on_successful_calls")}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
