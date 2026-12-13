"""One structured medication request keeps every blocking finding."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "191"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = Path("/tmp/patent-structured-shield-home")
    home.mkdir(parents=True, exist_ok=True)
    audit_path = home / "audit.jsonl"
    if audit_path.exists():
        audit_path.unlink()
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "191", "ROS_HOME": str(home), "MED_AGENT_WS": workspace})
    health = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node", "--ros-args",
         "-p", f"rules_path:={workspace}/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=" + str(audit_path)],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("cpp_structured_shield_probe")
    decisions = []
    node.create_subscription(String, "/medication_safety_decision",
                             lambda msg: decisions.append(json.loads(msg.data)), 10)
    request = node.create_publisher(String, "/medication_safety_request", 10)
    try:
        time.sleep(2.0)
        request.publish(String(data=json.dumps({
            "drug": "布洛芬",
            "dose_mg": 600,
            "frequency_per_day": 3,
            "patient": {
                "current_medications": ["阿司匹林"],
                "conditions": ["胃溃疡"],
            },
        }, ensure_ascii=False)))
        deadline = time.time() + 8
        while time.time() < deadline and not decisions:
            rclpy.spin_once(node, timeout_sec=0.1)
        decision = decisions[-1] if decisions else {}
        rules = [item.get("rule") for item in decision.get("violations", [])]
        messages = " ".join(item.get("message", "") for item in decision.get("violations", []))
        audit = ""
        if audit_path.exists():
            audit = audit_path.read_text(encoding="utf-8")
        report = {
            "allowed": decision.get("allowed"),
            "rules": rules,
            "audited": decision.get("audited"),
            "audit_has_decision": "dose_daily_over_limit" in audit and "胃溃疡" in audit,
        }
        ok = (
            report["allowed"] is False
            and "dose_single_over_limit" in rules
            and "dose_daily_over_limit" in rules
            and "drug_interaction" in rules
            and "contraindication" in rules
            and "阿司匹林" in messages
            and "胃溃疡" in messages
            and report["audited"] is True
            and report["audit_has_decision"] is True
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
