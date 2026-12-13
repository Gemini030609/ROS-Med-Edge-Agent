"""Check that deep idle drops vital samples closer than the monitor interval.

The health runtime is started in a fresh ROS domain. Three samples are
accepted while awake. A transient-local /power_state then sets a two-second
deep-idle interval, and a burst inside that window must not grow the timeline.
One sample after the interval must be stored.
"""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import String


def vital_values(timelines: list[dict]) -> list[float]:
    if not timelines:
        return []
    data = timelines[-1].get("context_packet", {}).get("data", {})
    return [item.get("value") for item in data.get("vital", [])]


class Probe(Node):
    def __init__(self) -> None:
        super().__init__("cpp_deep_idle_monitor_probe")
        self.timelines: list[dict] = []
        self.create_subscription(
            String, "/health_event_timeline",
            lambda msg: self.timelines.append(json.loads(msg.data)), 30)
        self.vital_pub = self.create_publisher(String, "/vital_sample", 10)
        power_qos = QoSProfile(
            depth=1,
            reliability=ReliabilityPolicy.RELIABLE,
            durability=DurabilityPolicy.TRANSIENT_LOCAL,
        )
        self.power_pub = self.create_publisher(String, "/power_state", power_qos)

    def send_vital(self, value: float) -> None:
        self.vital_pub.publish(String(data=json.dumps({
            "metric": "sbp",
            "ts": time.time(),
            "value": value,
            "device_id": "deep-idle-probe",
        })))
        for _ in range(2):
            rclpy.spin_once(self, timeout_sec=0.05)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.05)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "141"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-deep-idle-home"
    import shutil
    shutil.rmtree(home, ignore_errors=True)
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_HOME": home, "MED_AGENT_WS": workspace})
    binary = os.path.join(
        workspace, "install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node")
    process = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "rules_path:=" + workspace + "/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=" + home + "/audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    report: dict = {}
    try:
        node.spin_for(2.0)
        deadline = time.time() + 20.0
        while time.time() < deadline and len(vital_values(node.timelines)) < 3:
            node.send_vital(120.0)
            node.spin_for(0.25)
        report["awake"] = vital_values(node.timelines)
        node.power_pub.publish(String(data=json.dumps({
            "phase": "deep_idle",
            "cloud_first": True,
            "monitor_interval_sec": 2,
        })))
        node.spin_for(1.0)
        for _ in range(3):
            node.send_vital(121.0)
        node.spin_for(0.6)
        report["during_idle_burst"] = vital_values(node.timelines)
        node.spin_for(2.2)
        node.send_vital(122.0)
        deadline = time.time() + 3.0
        while time.time() < deadline and len(node.timelines) < 4:
            node.spin_for(0.1)
        report["after_interval"] = vital_values(node.timelines)
        report["timeline_messages"] = len(node.timelines)
        ok = (report["awake"] == [120.0, 120.0, 120.0]
              and report["during_idle_burst"] == [120.0, 120.0, 120.0]
              and report["after_interval"] == [120.0, 120.0, 120.0, 122.0])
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
            process.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
