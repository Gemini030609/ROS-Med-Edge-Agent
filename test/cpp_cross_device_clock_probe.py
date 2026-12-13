"""Voice, vital and image observations cluster only after each device clock is removed."""

from __future__ import annotations

import json
import math
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "196"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-cross-clock-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "196", "ROS_HOME": home, "MED_AGENT_WS": workspace})
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node"
    process = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "timeline_window_ms:=1000.0",
         "-p", "rules_path:=" + workspace + "/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=" + home + "/audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Node("cpp_cross_device_clock_probe")
    timelines = []
    node.create_subscription(
        String, "/health_event_timeline",
        lambda msg: timelines.append(json.loads(msg.data)), 30)
    voice = node.create_publisher(String, "/health_event_input", 10)
    vital = node.create_publisher(String, "/vital_sample", 10)
    image = node.create_publisher(String, "/vision_analysis_result", 10)
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        voice.publish(String(data=json.dumps({
            "modality": "voice", "local_ts": 10000.0, "timestamp_unit": "ms",
            "clock_offset_ms": 0.0, "device_id": "voice-clock", "payload": {"source": "voice"},
        }, ensure_ascii=False)))
        vital.publish(String(data=json.dumps({
            "metric": "sbp", "value": 120.0, "ts": 10.5, "clock_offset_ms": 500.0,
            "device_id": "cuff-clock",
        })))
        image.publish(String(data=json.dumps({
            "status": "ok", "image_usable": True, "record_id": "img-clock",
            "body_part": "手臂", "description": "可见皮肤区域", "risk_level": "low",
            "timestamp": 9800.0, "timestamp_unit": "ms", "clock_offset_ms": -200.0,
        }, ensure_ascii=False)))
        deadline = time.time() + 8
        event = {}
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
            if not timelines:
                continue
            latest = timelines[-1]
            events = latest.get("events") or []
            if latest.get("count") == 1 and events and len(events[0].get("members", [])) == 3:
                event = events[0]
                break
        local = [10000.0, 10500.0, 9800.0]
        mean = sum(local) / len(local)
        expected = math.sqrt(sum((item - mean) ** 2 for item in local) / len(local))
        modalities = set(event.get("modalities") or [])
        report = {
            "anchor": event.get("anchor_ts"),
            "modalities": sorted(modalities),
            "members": len(event.get("members") or []),
            "alignment_mean": event.get("alignment_mean_ms"),
            "corrected_rmse": event.get("clock_sync_rmse_ms"),
            "uncorrected_rmse": event.get("clock_sync_rmse_uncorrected_ms"),
            "expected_uncorrected": expected,
        }
        ok = (
            report["members"] == 3
            and modalities == {"voice", "vital", "image"}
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
