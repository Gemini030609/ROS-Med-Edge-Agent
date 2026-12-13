"""The standalone cascade verifier uses the same tunable confidence gate."""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "205"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "205",
        "ROS_HOME": "/tmp/patent-verify-threshold-home",
        "MED_AGENT_WS": workspace,
    })
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    health = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node", "--ros-args",
         "-p", f"rules_path:={workspace}/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=/tmp/patent-verify-threshold-audit.jsonl",
         "-p", "cascade_confidence_min:=0.4"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("verify_threshold_probe")
    results = []
    node.create_subscription(String, "/cascade_verify_result", lambda msg: results.append(msg.data), 10)
    request = node.create_publisher(String, "/cascade_verify_request", 10)
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        for probe_id, confidence in (("above", 0.45), ("below", 0.3)):
            request.publish(String(data=json.dumps({
                "probe_id": probe_id,
                "text": "建议休息并复测。",
                "confidence": confidence,
                "evidence": ["建议休息并复测。"],
            }, ensure_ascii=False)))
            deadline = time.time() + 6
            while time.time() < deadline and not any(probe_id in item for item in results):
                rclpy.spin_once(node, timeout_sec=0.1)
        parsed = {json.loads(item).get("probe_id"): json.loads(item) for item in results}
        report = {
            "above_passed": parsed.get("above", {}).get("passed"),
            "below_passed": parsed.get("below", {}).get("passed"),
            "confidence_min": parsed.get("above", {}).get("confidence_min"),
            "below_confidence_check": next(
                (item.get("passed") for item in parsed.get("below", {}).get("checks", [])
                 if item.get("name") == "confidence_gate"), None),
        }
        ok = (
            report["above_passed"] is True
            and report["below_passed"] is False
            and abs(float(report["confidence_min"]) - 0.4) < 1e-6
            and report["below_confidence_check"] is False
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
