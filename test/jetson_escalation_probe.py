#!/usr/bin/env python3
"""Critical vital must reach local voice, family, and emergency topics."""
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
         "-p", "audit_log_path:=/tmp/patent-escalation-audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    rclpy.init()
    node = Node("escalation_watch")
    seen = {name: [] for name in ("local", "family", "emergency", "alert")}
    for topic, key in (
        ("/health_alert_local_voice", "local"),
        ("/health_alert_family_push", "family"),
        ("/health_alert_emergency_contact", "emergency"),
        ("/proactive_health_alert", "alert"),
    ):
        node.create_subscription(String, topic, lambda msg, key=key: seen[key].append(msg.data), 10)
    pub = node.create_publisher(String, "/vital_sample", 10)
    result = {}
    try:
        time.sleep(1.5)
        pub.publish(String(data=json.dumps({"metric": "sbp", "value": 180, "ts": time.time()})))
        deadline = time.time() + 8
        while time.time() < deadline and not all(seen.values()):
            rclpy.spin_once(node, timeout_sec=0.1)
        alert = json.loads(seen["alert"][-1]) if seen["alert"] else {}
        steps = alert.get("escalation_steps", [])
        channels = [step.get("channel") for step in steps]
        result = {
            "channels": channels,
            "statuses": [step.get("status") for step in steps],
            "latencies": [step.get("latency_ms") for step in steps],
            "tts_text_present": any(seen[key] for key in ("local", "family", "emergency")),
            "level": alert.get("level"),
        }
        result["passed"] = (
            channels == ["local_voice", "family_push", "emergency_contact"]
            and result["statuses"] == ["published", "published", "published"]
            and all(isinstance(item, (int, float)) for item in result["latencies"])
            and result["level"] == "critical"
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
