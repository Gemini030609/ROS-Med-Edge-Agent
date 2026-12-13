"""Clock correction must change which observations share a health event."""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


class Probe(Node):
    def __init__(self) -> None:
        super().__init__("cpp_timeline_alignment_probe")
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
    os.environ["ROS_DOMAIN_ID"] = "182"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-timeline-align-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "182", "ROS_HOME": home, "MED_AGENT_WS": workspace})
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
            ("voice", 100000.0, 0.0),
            ("vital", 105000.0, 4500.0),
            ("image", 105000.0, 0.0),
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
            if node.timelines and node.timelines[-1].get("count") == 2:
                break
        latest = node.timelines[-1] if node.timelines else {}
        events = latest.get("events", [])
        first = events[0] if events else {}
        second = events[1] if len(events) > 1 else {}
        packet = latest.get("context_packet", {})
        report = {
            "count": latest.get("count"),
            "first_modalities": first.get("modalities"),
            "first_anchor": first.get("anchor_ts"),
            "first_mean": first.get("alignment_mean_ms"),
            "first_max": first.get("alignment_max_ms"),
            "second_modalities": second.get("modalities"),
            "second_anchor": second.get("anchor_ts"),
            "packet_event": packet.get("event_id"),
            "packet_mean": packet.get("alignment_mean_ms"),
        }
        ok = (
            report["count"] == 2
            and report["first_modalities"] == ["voice", "vital"]
            and abs(float(report["first_anchor"]) - 100000.0) < 0.1
            and abs(float(report["first_mean"]) - 250.0) < 0.1
            and abs(float(report["first_max"]) - 500.0) < 0.1
            and report["second_modalities"] == ["image"]
            and abs(float(report["second_anchor"]) - 105000.0) < 0.1
            and packet.get("event_id") == "HE-2"
            and abs(float(packet.get("alignment_mean_ms", -1)) - 0.0) < 0.1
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
