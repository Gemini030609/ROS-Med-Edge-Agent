"""Cascade verification counts drug names and Chinese dose units as facts."""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "193"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-fact-support-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "193", "ROS_HOME": home, "MED_AGENT_WS": workspace})
    health = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node", "--ros-args",
         "-p", f"rules_path:={workspace}/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=" + home + "/audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("cpp_fact_support_probe")
    results = []
    node.create_subscription(String, "/cascade_verify_result", lambda msg: results.append(json.loads(msg.data)), 10)
    request = node.create_publisher(String, "/cascade_verify_request", 10)
    try:
        time.sleep(2.0)
        cases = [
            ("dose-only", "布洛芬每次400毫克。", ["文献只写了400mg。"]),
            ("supported", "布洛芬每次400毫克。", ["布洛芬每次400毫克。"]),
            ("absolute", "这个方法一定能治好。", ["这个方法一定能治好。"]),
        ]
        for probe_id, text, evidence in cases:
            request.publish(String(data=json.dumps({
                "probe_id": probe_id,
                "text": text,
                "confidence": 0.95,
                "evidence": evidence,
            }, ensure_ascii=False)))
            deadline = time.time() + 6
            while time.time() < deadline and not any(item.get("probe_id") == probe_id for item in results):
                rclpy.spin_once(node, timeout_sec=0.1)
        parsed = {item.get("probe_id"): item for item in results}
        dose = parsed.get("dose-only", {})
        supported = parsed.get("supported", {})
        absolute = parsed.get("absolute", {})
        report = {
            "dose_ratio": dose.get("support_ratio"),
            "dose_passed": dose.get("passed"),
            "supported_ratio": supported.get("support_ratio"),
            "supported_passed": supported.get("passed"),
            "absolute_passed": absolute.get("passed"),
            "absolute_format": next(
                (item.get("passed") for item in absolute.get("checks", []) if item.get("name") == "format_compliance"),
                None),
        }
        ok = (
            abs(float(report["dose_ratio"]) - 0.5) < 1e-6
            and report["dose_passed"] is False
            and abs(float(report["supported_ratio"]) - 1.0) < 1e-6
            and report["supported_passed"] is True
            and report["absolute_passed"] is False
            and report["absolute_format"] is False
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
