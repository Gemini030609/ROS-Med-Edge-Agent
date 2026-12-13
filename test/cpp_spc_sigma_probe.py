"""A wider sigma limit keeps a moderate systolic rise at the medical watch level."""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "206"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "206",
        "ROS_HOME": "/tmp/patent-spc-sigma-home",
        "MED_AGENT_WS": workspace,
    })
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    health = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node", "--ros-args",
         "-p", f"rules_path:={workspace}/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=/tmp/patent-spc-sigma-audit.jsonl",
         "-p", "spc_sigma_limit:=6.0"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("spc_sigma_probe")
    alerts = []
    node.create_subscription(String, "/proactive_health_alert", lambda msg: alerts.append(msg.data), 10)
    pub = node.create_publisher(String, "/vital_sample", 10)
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        for index in range(24):
            pub.publish(String(data=json.dumps({"metric": "sbp", "value": 90 if index % 2 == 0 else 110, "ts": time.time()})))
            rclpy.spin_once(node, timeout_sec=0.02)
        time.sleep(0.4)
        before = len(alerts)
        pub.publish(String(data=json.dumps({"metric": "sbp", "value": 150, "ts": time.time()})))
        deadline = time.time() + 6
        while time.time() < deadline and len(alerts) == before:
            rclpy.spin_once(node, timeout_sec=0.1)
        fresh = [json.loads(item) for item in alerts[before:]]
        report = {
            "alerts_before": before,
            "rules": [item.get("rule") for item in fresh],
            "levels": [item.get("level") for item in fresh],
            "values": [item.get("value") for item in fresh],
        }
        ok = (
            report["alerts_before"] == 0
            and report["rules"] == ["medical_threshold"]
            and report["levels"] == ["watch"]
            and report["values"] == [150]
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        health.terminate()
        try:
            health.wait(timeout=5)
        except subprocess.TimeoutExpired:
            health.kill()


if __name__ == "__main__":
    raise SystemExit(main())
