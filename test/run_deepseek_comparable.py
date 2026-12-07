"""Run the Jetson benchmark prompt against DeepSeek with resumable results."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from run_jetson_validation import DATASET, percentile, prompt_for, score


API_URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-chat"
DEFAULT_OUTPUT = Path(__file__).resolve().parent / "deepseek_comparable_result.json"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--max-tokens", type=int, default=220)
    args = parser.parse_args()

    key = getpass.getpass("DeepSeek API key: ").strip()
    if not key:
        raise SystemExit("An API key is required")

    raw = args.dataset.read_bytes()
    dataset = json.loads(raw)
    cases = dataset["cases"][: args.limit]
    checkpoint = args.output.with_suffix(".jsonl")
    rows = []
    if checkpoint.exists():
        rows = [json.loads(line) for line in checkpoint.read_text(encoding="utf-8").splitlines() if line]
        if any(row["model"] != MODEL for row in rows):
            raise SystemExit("Checkpoint model mismatch")
    done = {row["id"] for row in rows}

    for index, case in enumerate(cases, 1):
        if case["id"] in done:
            continue
        payload = {
            "model": MODEL,
            "messages": [{"role": "user", "content": prompt_for(case)}],
            "temperature": 0,
            "max_tokens": args.max_tokens,
            "stream": False,
        }
        request = urllib.request.Request(
            API_URL,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        answer, usage, finish_reason, error = "", {}, None, None
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                result = json.load(response)
            choice = result["choices"][0]
            answer = choice["message"].get("content") or ""
            usage = result.get("usage") or {}
            finish_reason = choice.get("finish_reason")
        except urllib.error.HTTPError as exc:
            error = f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, json.JSONDecodeError) as exc:
            error = type(exc).__name__
        row = {
            "id": case["id"],
            "model": MODEL,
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
        if error == "HTTP 402":
            break
        time.sleep(0.15)

    rows.sort(key=lambda row: next(i for i, case in enumerate(cases) if case["id"] == row["id"]))
    successful = [row for row in rows if not row["error"]]
    latencies = [row["latency_ms"] for row in successful]
    output = {
        "schema_version": "1.0",
        "evaluation_type": "real_cloud_model_comparable_validation",
        "model": MODEL,
        "api_endpoint": API_URL,
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset_name": dataset["dataset_name"],
        "dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "sample_count": len(cases),
        "completed_calls": len(rows),
        "successful_calls": len(successful),
        "failed_calls": len(rows) - len(successful),
        "truncated_calls": sum(row["finish_reason"] == "length" for row in successful),
        "constrained_task_pass_rate_on_successful_calls": round(
            sum(row["constrained_task_pass"] for row in successful) / len(successful), 4
        ) if successful else None,
        "mean_latency_ms_on_successful_calls": round(statistics.mean(latencies), 2) if latencies else None,
        "p95_latency_ms_on_successful_calls": percentile(latencies, 0.95),
        "generation_limit_tokens": args.max_tokens,
        "limitations": [
            "Synthetic questions; no independent clinical expert validation.",
            "Literal must_include/forbidden_claims matching is not medical accuracy.",
            "Cloud network latency and Jetson device latency are not directly comparable.",
        ],
        "rows": rows,
    }
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: output[key] for key in (
        "sample_count", "completed_calls", "successful_calls", "failed_calls",
        "truncated_calls", "constrained_task_pass_rate_on_successful_calls",
        "mean_latency_ms_on_successful_calls", "p95_latency_ms_on_successful_calls",
    )}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
