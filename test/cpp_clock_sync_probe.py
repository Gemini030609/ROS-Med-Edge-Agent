"""Same-instant observations from skewed clocks should sync to a zero residual."""

from __future__ import annotations

import json
import math
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


class Probe(Node):
    def __init__(self) -> None:
        super().__init__("cpp_clock_sync_probe")
        self.timelines = []
        self.create_subscription(
            String, "/health_event_timeline",
            lambda msg: self.timelines.append(json.loads(msg.data)), 30)
        self.events = self.create_publisher(String, "/health_event_input", 10)

    def send(self, payload: dict) -> None:
        self.events.publish(String(data=json.dumps(payload, ensure_ascii=False)))
        for _ in range(4):
            rclpy.spin_once(self, timeout_sec=0.05)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "187"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-clock-sync-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "187", "ROS_HOME": home, "MED_AGENT_WS": workspace})
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node"
    process = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "timeline_window_ms:=1000.0",
         "-p", "rules_path:=" + workspace + "/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=" + home + "/audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        time.sleep(2.0)
        samples = [
            ("voice", 10000.0, 0.0),
            ("vital", 10500.0, 500.0),
            ("image", 9800.0, -200.0),
        ]
        for modality, local_ts, offset in samples:
            node.send({
                "modality": modality,
                "local_ts": local_ts,
                "timestamp_unit": "ms",
                "clock_offset_ms": offset,
                "device_id": modality + "-clock",
                "payload": {"source": modality},
            })
        deadline = time.time() + 8
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
            events = node.timelines[-1].get("events", []) if node.timelines else []
            if node.timelines and node.timelines[-1].get("count") == 1 and len(events[0].get("members", [])) == 3:
                break
        latest = node.timelines[-1] if node.timelines else {}
        event = (latest.get("events") or [{}])[0]
        local = [10000.0, 10500.0, 9800.0]
        mean = sum(local) / len(local)
        expected = math.sqrt(sum((item - mean) ** 2 for item in local) / len(local))
        report = {
            "count": latest.get("count"),
            "members": event.get("modalities"),
            "anchor": event.get("anchor_ts"),
            "alignment_mean": event.get("alignment_mean_ms"),
            "corrected_rmse": event.get("clock_sync_rmse_ms"),
            "uncorrected_rmse": event.get("clock_sync_rmse_uncorrected_ms"),
            "expected_uncorrected": expected,
        }
        ok = (
            report["count"] == 1
            and report["members"] == ["voice", "vital", "image"]
            and abs(float(report["anchor"]) - 10000.0) < 0.1
            and abs(float(report["alignment_mean"]) - 0.0) < 0.1
            and abs(float(report["corrected_rmse"]) - 0.0) < 0.1
            and abs(float(report["uncorrected_rmse"]) - expected) < 0.05
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == "__main__":
    raise SystemExit(main())
