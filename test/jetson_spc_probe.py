#!/usr/bin/env python3
"""SPC adjusts an alert only after a medical threshold is already crossed."""
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

ROOT = Path(os.environ.get("MED_AGENT_WS", Path.home() / "Desktop/med-agent_ws"))
BIN = ROOT / "install/med_agent_cpp/lib/med_agent_cpp"


def main():
    env = os.environ.copy()
    proc = subprocess.Popen(
        [str(BIN / "health_runtime_cpp_node"), "--ros-args",
         "-p", f"rules_path:={ROOT / 'src/med_agent/config/medication_safety_rules.json'}",
         "-p", "audit_log_path:=/tmp/patent-spc-audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    rclpy.init()
    node = Node("spc_watch")
    alerts, observations = [], []
    node.create_subscription(String, "/proactive_health_alert", lambda m: alerts.append(m.data), 10)
    node.create_subscription(String, "/health_spc_observation", lambda m: observations.append(m.data), 10)
    pub = node.create_publisher(String, "/vital_sample", 10)

    def send(value):
        pub.publish(String(data=json.dumps({"metric": "sbp", "value": value, "ts": time.time()})))
        for _ in range(4):
            rclpy.spin_once(node, timeout_sec=0.05)

    result = {}
    try:
        time.sleep(1.5)
        for value in (118, 122, 119, 121, 120, 118, 123, 119, 121, 120,
                      118, 122, 119, 121, 120, 118, 123, 119, 121, 120,
                      118, 122, 119, 121):
            send(value)
        before = len(alerts)
        send(132)
        time.sleep(0.4)
        for _ in range(6):
            rclpy.spin_once(node, timeout_sec=0.05)
        observed = len(observations)
        send(150)
        time.sleep(0.4)
        for _ in range(6):
            rclpy.spin_once(node, timeout_sec=0.05)
        send(151)
        time.sleep(0.4)
        for _ in range(6):
            rclpy.spin_once(node, timeout_sec=0.05)
        alert = json.loads(alerts[-1]) if len(alerts) > before else {}
        channels = [step.get("channel") for step in alert.get("escalation_steps", [])]
        result = {
            "baseline_alerts": before,
            "observations": observed,
            "alerts_after": len(alerts) - before,
            "rule": alert.get("rule"),
            "level": alert.get("level"),
            "channels": channels,
        }
        result["passed"] = (
            before == 0 and observed >= 1 and result["alerts_after"] == 1
            and result["rule"] == "three_sigma" and result["level"] == "warning"
            and channels == ["local_voice", "family_push"]
        )
    finally:
        node.destroy_node()
        rclpy.shutdown()
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result.get("passed") else 1)


if __name__ == "__main__":
    main()
