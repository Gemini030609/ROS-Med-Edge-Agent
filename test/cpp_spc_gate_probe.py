"""SPC without a medical threshold stays internal, and a repeated critical alert is suppressed."""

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
        super().__init__("cpp_spc_gate_probe")
        self.alerts = []
        self.observations = []
        self.channels = {"local": 0, "family": 0, "emergency": 0}
        self.create_subscription(String, "/proactive_health_alert",
                                 lambda msg: self.alerts.append(json.loads(msg.data)), 10)
        self.create_subscription(String, "/health_spc_observation",
                                 lambda msg: self.observations.append(json.loads(msg.data)), 10)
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
        self.vitals.publish(String(data=json.dumps({
            "metric": "sbp", "ts": time.time(), "value": value,
        })))
        for _ in range(2):
            rclpy.spin_once(self, timeout_sec=0.05)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "213"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-spc-gate-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "213", "ROS_HOME": home, "MED_AGENT_WS": workspace})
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
        for _ in range(23):
            node.send(120.0)
        node.send(130.0)
        time.sleep(0.4)
        observed = [item for item in node.observations if item.get("emitted") is False]
        before_alerts = len(node.alerts)
        node.send(180.0)
        node.send(180.0)
        deadline = time.time() + 4
        while time.time() < deadline and len(node.alerts) < 1:
            rclpy.spin_once(node, timeout_sec=0.1)
        time.sleep(0.4)
        report = {
            "internal_rules": [item.get("rule") for item in observed],
            "alert_count": len(node.alerts),
            "alert_level": node.alerts[-1].get("level") if node.alerts else "",
            "channels": node.channels,
            "alerts_before_crisis": before_alerts,
        }
        ok = (
            "three_sigma" in report["internal_rules"]
            and report["alerts_before_crisis"] == 0
            and report["alert_count"] == 1
            and report["alert_level"] == "critical"
            and report["channels"] == {"local": 1, "family": 1, "emergency": 1}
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
