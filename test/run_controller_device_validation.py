"""Measure controller writes and process-restart recovery on the selected host."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


FRAGMENT = "片"


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def controller_class(workspace: Path):
    sys.path.insert(0, str(workspace / "src" / "med_agent"))
    from utils.edge_cloud_state import EdgeCloudStateSync

    return EdgeCloudStateSync


def run_child(workspace: Path, runtime: Path, count: int) -> None:
    sync_class = controller_class(workspace)
    sync = sync_class(str(runtime))
    task_id = sync.begin_task("固定长度流式输出", "health_report", {"target": "local"})
    latencies_ns = []
    for _ in range(count):
        started = time.perf_counter_ns()
        sync.append_partial(FRAGMENT, who="edge")
        latencies_ns.append(time.perf_counter_ns() - started)
    record = {
        "task_id": task_id,
        "vector": sync.get_public_status()["vector"],
        "latencies_ns": latencies_ns,
        "wal_bytes": Path(sync.wal_path).stat().st_size,
        "snapshot_bytes": Path(sync.path).stat().st_size if Path(sync.path).exists() else 0,
    }
    with (runtime / "measurement.json").open("w", encoding="utf-8") as stream:
        json.dump(record, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os._exit(0)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--runtime-parent", type=Path)
    parser.add_argument("--count", type=int, default=128)
    parser.add_argument("--child-dir", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    source = workspace / "src" / "med_agent" / "utils" / "edge_cloud_state.py"
    if not source.is_file() or args.count < 1:
        parser.error("--workspace must contain controller source and --count must be positive")
    if args.child_dir:
        run_child(workspace, args.child_dir, args.count)
        return
    if args.output is None:
        parser.error("--output is required")
    if args.runtime_parent is None or not args.runtime_parent.is_dir():
        parser.error("--runtime-parent must name an existing directory on the storage under test")
    runtime_parent = args.runtime_parent.resolve()

    with tempfile.TemporaryDirectory(prefix="medagent_controller_device_", dir=runtime_parent) as temporary:
        runtime = Path(temporary)
        child = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--workspace", str(workspace),
             "--count", str(args.count), "--child-dir", str(runtime)],
            capture_output=True, text=True, check=False,
        )
        if child.returncode != 0:
            raise RuntimeError(f"measurement process failed ({child.returncode}): {child.stderr[-1000:]}")
        measurement = json.loads((runtime / "measurement.json").read_text(encoding="utf-8"))
        sync_class = controller_class(workspace)
        started = time.perf_counter_ns()
        recovered = sync_class(str(runtime))
        recovery_ms = (time.perf_counter_ns() - started) / 1_000_000
        status = recovered.get_public_status()
        recovery_ok = (
            status["wal_replay_error"] is None
            and status["task_id"] == measurement["task_id"]
            and status["vector"] == measurement["vector"]
            and recovered.replay_partial_log() == FRAGMENT * args.count
        )
        latencies_ms = [value / 1_000_000 for value in measurement["latencies_ns"]]
        result = {
            "evaluation_type": "controller_process_restart_device_measurement",
            "completed_at_utc": datetime.now(timezone.utc).isoformat(),
            "hostname": platform.node(),
            "architecture": platform.machine(),
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "controller_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "workspace": str(workspace),
            "runtime_parent": str(runtime_parent),
            "fragment_count": args.count,
            "fragment_utf8_bytes": len(FRAGMENT.encode("utf-8")),
            "append_latency_ms": {
                "mean": round(statistics.mean(latencies_ms), 4),
                "p50": round(percentile(latencies_ms, 0.5), 4),
                "p95": round(percentile(latencies_ms, 0.95), 4),
                "max": round(max(latencies_ms), 4),
                "samples": [round(value, 4) for value in latencies_ms],
            },
            "recovery_ms": round(recovery_ms, 4),
            "recovery_ok": recovery_ok,
            "wal_bytes": measurement["wal_bytes"],
            "snapshot_bytes": measurement["snapshot_bytes"],
            "limitations": [
                "Synthetic one-character fragments on one process and one filesystem; no concurrency.",
                "Append timing includes controller work, WAL fsync, and periodic snapshot work.",
                "The worker exits after all appends; this is process restart, not power loss or an interruption mid-write.",
                "Recovery timing excludes Python interpreter startup and module import.",
            ],
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: result[key] for key in ("hostname", "architecture", "fragment_count", "recovery_ok", "recovery_ms", "append_latency_ms") if key != "append_latency_ms"} | {"append_p95_ms": result["append_latency_ms"]["p95"]}, ensure_ascii=False))
    if not recovery_ok:
        raise SystemExit("controller recovery verification failed")


if __name__ == "__main__":
    main()
