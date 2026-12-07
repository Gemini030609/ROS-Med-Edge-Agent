"""Measure local WAL growth for fixed-size streamed fragments."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src" / "med_agent"))
from utils.edge_cloud_state import EdgeCloudStateSync


def run() -> dict:
    rows = []
    fragment = "片"
    for count in (32, 128, 512):
        with tempfile.TemporaryDirectory(prefix="medagent_wal_size_") as temp:
            sync = EdgeCloudStateSync(temp)
            sync.begin_task("固定长度流式输出", "health_report", {"target": "local"})
            baseline_bytes = Path(sync.wal_path).stat().st_size
            for _ in range(count):
                sync.append_partial(fragment, who="edge")
            wal = Path(sync.wal_path)
            events = [json.loads(line) for line in wal.read_text(encoding="utf-8").splitlines()]
            partial_bytes = sum(
                len((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                for event in events if event["type"] == "partial"
            )
            rows.append({
                "fragment_count": count,
                "response_utf8_bytes": len(sync.replay_partial_log().encode("utf-8")),
                "wal_bytes": wal.stat().st_size,
                "wal_bytes_after_begin": wal.stat().st_size - baseline_bytes,
                "partial_event_bytes": partial_bytes,
                "max_partial_event_bytes": max(
                    len((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                    for event in events if event["type"] == "partial"
                ),
            })
            recovered = EdgeCloudStateSync(temp)
            assert recovered.replay_partial_log() == fragment * count
    source = ROOT.parent / "src" / "med_agent" / "utils" / "edge_cloud_state.py"
    return {
        "evaluation_type": "local_wal_size_scaling",
        "controller_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "fragment": fragment,
        "fragment_utf8_bytes": len(fragment.encode("utf-8")),
        "rows": rows,
        "limitations": [
            "Local synthetic streaming; no Jetson device or power-loss measurement.",
            "WAL includes begin and periodic checkpoint events; no task completion or compaction.",
            "Byte counts vary slightly with timestamps, counters, and lease expiry serialization.",
        ],
    }


if __name__ == "__main__":
    result = run()
    output = ROOT / "controller_wal_size_result.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["rows"], ensure_ascii=False))
