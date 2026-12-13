"""Eight points on one side of the mean are recorded internally when no medical threshold is hit."""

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
        super().__init__("cpp_eight_point_probe")
        self.alerts = []
        self.observations = []
        self.create_subscription(String, "/proactive_health_alert",
                                 lambda msg: self.alerts.append(json.loads(msg.data)), 10)
        self.create_subscription(String, "/health_spc_observation",
                                 lambda msg: self.observations.append(json.loads(msg.data)), 10)
        self.vitals = self.create_publisher(String, "/vital_sample", 10)

    def send(self, value: float) -> None:
        self.vitals.publish(String(data=json.dumps({"metric": "sbp", "ts": time.time(), "value": value})))
        for _ in range(2):
            rclpy.spin_once(self, timeout_sec=0.05)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "216"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-eight-point-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "216", "ROS_HOME": home, "MED_AGENT_WS": workspace})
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
        for _ in range(16):
            node.send(100.0)
        for _ in range(8):
            node.send(110.0)
        time.sleep(0.5)
        rules = [item.get("rule") for item in node.observations if item.get("emitted") is False]
        report = {
            "rules": rules,
            "alert_count": len(node.alerts),
        }
        ok = "eight_point_shift" in rules and report["alert_count"] == 0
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
