"""Check that controller measurements and report numbers describe current source."""

from __future__ import annotations

import hashlib
import json
import statistics
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TEST = ROOT / "test"
REPORT = ROOT / "创新模块验证报告.md"
SOURCE = ROOT / "src" / "med_agent" / "utils" / "edge_cloud_state.py"


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def main() -> None:
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    report = REPORT.read_text(encoding="utf-8")
    names = (
        "controller_wal_size_result.json",
        "controller_packet_size_result.json",
        "controller_device_validation_windows_local.json",
    )
    results = {name: json.loads((TEST / name).read_text(encoding="utf-8")) for name in names}
    for name, result in results.items():
        check(result["controller_sha256"] == digest, f"{name}: stale controller source hash")

    wal = results["controller_wal_size_result.json"]
    check(wal["evaluation_type"] == "local_wal_size_scaling", "unexpected WAL experiment type")
    for row in wal["rows"]:
        check(row["response_utf8_bytes"] == row["fragment_count"] * wal["fragment_utf8_bytes"],
              "WAL response byte count mismatch")
        line = (f"| {row['fragment_count']} | {row['response_utf8_bytes']} B | "
                f"{row['wal_bytes']:,} B | {row['partial_event_bytes']:,} B | "
                f"{row['max_partial_event_bytes']} B |")
        check(line in report, f"report WAL row missing or stale: {row['fragment_count']}")

    packets = results["controller_packet_size_result.json"]
    check(packets["evaluation_type"] == "synthetic_packet_size_scaling", "unexpected packet experiment type")
    for row in packets["rows"]:
        line = (f"| {row['conversation_turns']} | {row['full_conversation_bytes']} B | "
                f"{row['cloud_packet_bytes']} B | {row['included_recent_turns']} |")
        check(line in report, f"report packet row missing or stale: {row['conversation_turns']}")

    device = results["controller_device_validation_windows_local.json"]
    check(device["evaluation_type"] == "controller_process_restart_device_measurement",
          "unexpected device experiment type")
    check(device["architecture"] == "AMD64" and device["platform"].startswith("Windows"),
          "local result is not a Windows measurement")
    check(device["recovery_ok"], "process-restart recovery failed")
    samples = device["append_latency_ms"]["samples"]
    check(len(samples) == device["fragment_count"], "latency sample count mismatch")
    metrics = device["append_latency_ms"]
    check(abs(statistics.mean(samples) - metrics["mean"]) < 0.0001, "mean latency mismatch")
    for label, fraction in (("p50", 0.5), ("p95", 0.95)):
        check(abs(percentile(samples, fraction) - metrics[label]) < 0.0001,
              f"{label} latency mismatch")
    for value in (metrics["mean"], metrics["p50"], metrics["p95"], device["recovery_ms"]):
        check(f"{value:.4f} ms" in report, f"report local timing missing or stale: {value:.4f}")
    print(f"controller evidence verified: SHA-256 {digest}; 3 result files; report tables and local timing")


if __name__ == "__main__":
    main()
