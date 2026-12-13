"""A cuff reading keeps its own ISO timestamp and joins the voice observation."""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "194"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-raw-vital-clock-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "194", "ROS_HOME": home, "MED_AGENT_WS": workspace})
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node"
    process = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "timeline_window_ms:=1000.0",
         "-p", "rules_path:=" + workspace + "/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=" + home + "/audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=open(home + "/health.log", "w"))
    rclpy.init(args=None)
    node = Node("cpp_raw_vital_clock_probe")
    timelines = []
    node.create_subscription(
        String, "/health_event_timeline",
        lambda msg: timelines.append(json.loads(msg.data)), 30)
    voice = node.create_publisher(String, "/health_event_input", 10)
    cuff = node.create_publisher(String, "/vital_sign_raw", 10)
    try:
        time.sleep(2.0)
        voice_payload = json.dumps({
            "modality": "voice", "local_ts": 10000.0, "timestamp_unit": "ms",
            "clock_offset_ms": 0.0, "device_id": "voice-clock", "payload": {"source": "voice"},
        })
        cuff_payload = json.dumps({
            "metric_type": "blood_pressure",
            "metric_value": {"systolic": 120, "diastolic": 80},
            "timestamp": "1970-01-01T00:00:10.500Z",
            "clock_offset_ms": 500.0,
            "device_id": "cuff-1",
        })
        deadline = time.time() + 8
        event = {}
        next_publish = 0.0
        while time.time() < deadline:
            if time.time() >= next_publish:
                voice.publish(String(data=voice_payload))
                cuff.publish(String(data=cuff_payload))
                next_publish = time.time() + 0.5
            rclpy.spin_once(node, timeout_sec=0.1)
            if not timelines:
                continue
            latest = timelines[-1]
            events = latest.get("events") or []
            if latest.get("count") == 1 and events and len(events[0].get("members", [])) >= 3:
                event = events[0]
                break
        latest = timelines[-1] if timelines else {}
        if not event and latest.get("events"):
            event = latest["events"][-1]
        modalities = set(event.get("modalities") or [])
        corrected = [member.get("corrected_ts") for member in event.get("members") or []]
        child_ros = []
        try:
            raw_env = open(f"/proc/{process.pid}/environ", "rb").read().split(b"\0")
            child_ros = [item.decode("utf-8", "replace") for item in raw_env if item.startswith(b"ROS_")]
        except OSError as exc:
            child_ros = [str(exc)]
        report = {
            "child_ros": child_ros,
            "probe_domain": os.environ.get("ROS_DOMAIN_ID"),
            "subscribers": voice.get_subscription_count(),
            "timeline_count": len(timelines),
            "event_count": latest.get("count"),
            "anchor": event.get("anchor_ts"),
            "modalities": sorted(modalities),
            "members": len(event.get("members") or []),
            "corrected": corrected,
            "alignment_mean": event.get("alignment_mean_ms"),
        }
        ok = (
            modalities == {"voice", "vital"}
            and report["members"] == 3
            and all(abs(float(item) - 10000.0) < 0.1 for item in corrected)
            and abs(float(report["anchor"]) - 10000.0) < 0.1
            and abs(float(report["alignment_mean"]) - 0.0) < 0.1
        )
        log_path = home + "/health.log"
        if os.path.exists(log_path):
            report["health_log"] = open(log_path, encoding="utf-8", errors="replace").read()[-400:]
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
