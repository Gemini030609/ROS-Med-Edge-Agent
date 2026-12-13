"""Six rising points that reach the watch line are emitted as a warning trend."""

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
        super().__init__("cpp_six_point_probe")
        self.alerts = []
        self.channels = {"local": 0, "family": 0, "emergency": 0}
        self.create_subscription(String, "/proactive_health_alert",
                                 lambda msg: self.alerts.append(json.loads(msg.data)), 10)
        self.create_subscription(String, "/health_alert_local_voice",
                                 lambda msg: self._count("local"), 10)
        self.create_subscription(String, "/health_alert_family_push",
                                 lambda msg: self._count("family"), 10)
        self.create_subscription(String, "/health_alert_emergency_contact",
                                 lambda msg: self._count("emergency"), 10)
        self.vitals = self.create_publisher(String, "/vital_sample", 10)

    def _count(self, name: str) -> None:
        self.channels[name] += 1

    def send(self, value: float) -> None:
        self.vitals.publish(String(data=json.dumps({"metric": "sbp", "ts": time.time(), "value": value})))
        for _ in range(2):
            rclpy.spin_once(self, timeout_sec=0.05)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "215"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-six-point-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "215", "ROS_HOME": home, "MED_AGENT_WS": workspace})
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node"
    process = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "rules_path:=" + workspace + "/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=" + home + "/audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        time.sleep(2.0)
        for _ in range(18):
            node.send(130.0)
        for value in (100.0, 108.0, 116.0, 124.0, 132.0, 140.0):
            node.send(value)
        deadline = time.time() + 4
        while time.time() < deadline and not node.alerts:
            rclpy.spin_once(node, timeout_sec=0.1)
        drain = time.time() + 0.6
        while time.time() < drain:
            rclpy.spin_once(node, timeout_sec=0.05)
        alert = node.alerts[-1] if node.alerts else {}
        report = {
            "alert_count": len(node.alerts),
            "level": alert.get("level"),
            "rule": alert.get("rule"),
            "value": alert.get("value"),
            "channels": node.channels,
        }
        ok = (
            report["alert_count"] == 1
            and report["level"] == "warning"
            and report["rule"] == "six_point_trend"
            and report["value"] == 140.0
            and report["channels"] == {"local": 1, "family": 1, "emergency": 0}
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
