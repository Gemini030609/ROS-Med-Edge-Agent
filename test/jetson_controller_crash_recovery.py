"""Kill an active writer after acknowledged WAL appends and verify replay."""

import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.edge_cloud_state import EdgeCloudStateSync


FRAGMENTS = ["第一段。", "第二段。", "第三段。", "第四段。", "第五段。"]


def writer(runtime: Path):
    sync = EdgeCloudStateSync(str(runtime))
    task_id = sync.begin_task("模拟进程突停", "health_report", {"target": "local"})
    for fragment in FRAGMENTS[:3]:
        sync.append_partial(fragment, who="edge")
    sync.write_checkpoint(reason="before_process_kill", backend="local", force=True)
    for fragment in FRAGMENTS[3:]:
        sync.append_partial(fragment, who="edge")
    marker = {"task_id": task_id, "vector": sync.get_public_status()["vector"],
              "text": sync.replay_partial_log()}
    ready = runtime / "ready.json"
    with ready.open("w", encoding="utf-8") as stream:
        json.dump(marker, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    while True:
        time.sleep(1)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--writer":
        writer(Path(sys.argv[2]))
        return
    with tempfile.TemporaryDirectory(prefix="med-agent-kill-replay-") as temporary:
        runtime = Path(temporary)
        child = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--writer", str(runtime)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        try:
            ready = runtime / "ready.json"
            deadline = time.monotonic() + 15
            while not ready.is_file() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            if not ready.is_file():
                raise RuntimeError("writer did not acknowledge WAL appends")
            marker = json.loads(ready.read_text(encoding="utf-8"))
            child.kill()
            child.communicate(timeout=5)
            started = time.perf_counter()
            recovered = EdgeCloudStateSync(str(runtime))
            recovery_ms = round((time.perf_counter() - started) * 1000, 3)
            status = recovered.get_public_status()
            result = {
                "device": platform.node(),
                "architecture": platform.machine(),
                "test": "kill active writer after acknowledged fsynced appends; reload WAL",
                "writer_exit_code": child.returncode,
                "fragment_count": len(FRAGMENTS),
                "expected_text": marker["text"],
                "recovered_text": recovered.replay_partial_log(),
                "expected_vector": marker["vector"],
                "recovered_vector": status.get("vector"),
                "task_id_matches": status.get("task_id") == marker["task_id"],
                "wal_replay_error": status.get("wal_replay_error"),
                "partial_integrity_ok": status.get("partial_integrity_ok"),
                "recovery_ms": recovery_ms,
                "scope": "Process kill after acknowledged writes; no mid-fsync cut or device power loss",
            }
            result["passed"] = (
                child.returncode != 0
                and result["recovered_text"] == "".join(FRAGMENTS)
                and result["recovered_text"] == result["expected_text"]
                and result["recovered_vector"] == result["expected_vector"]
                and result["task_id_matches"]
                and result["wal_replay_error"] is None
                and result["partial_integrity_ok"] is True
            )
            Path(__file__).with_name("jetson_controller_crash_recovery_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("CRASH_RECOVERY_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not result["passed"]:
                raise SystemExit(1)
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)


if __name__ == "__main__":
    main()
