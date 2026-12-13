"""Voice reminder must block severe liver disease and write an audit row."""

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
        super().__init__("cpp_liver_audit_probe")
        self.answers = []
        self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "178"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-liver-audit-home3"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_HOME": home, "MED_AGENT_WS": workspace})
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args", "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        node.spin_for(2.0)
        node.asr.publish(String(data="提醒我晚上八点吃对乙酰氨基酚500mg，有严重肝功能不全"))
        deadline = time.time() + 8
        while time.time() < deadline and not node.answers:
            rclpy.spin_once(node, timeout_sec=0.1)
        answer = node.answers[-1] if node.answers else ""
        audit_path = os.path.join(home, "med_agent_runtime", "medication_reminder_audit.jsonl")
        row = {}
        raw_audit = ""
        report_error = ""
        if os.path.exists(audit_path):
            lines = [line for line in open(audit_path, encoding="utf-8").read().splitlines() if line.strip()]
            raw_audit = lines[-1] if lines else ""
            if raw_audit:
                try:
                    row = json.loads(raw_audit)
                except json.JSONDecodeError:
                    report_error = raw_audit[:180]
                    row = {}
            else:
                report_error = ""
        else:
            report_error = "missing"
        report = {
            "answer": answer,
            "audit_id": bool(row.get("audit_id")),
            "decision": row.get("decision"),
            "has_summary": bool(row.get("summary")),
            "blocked_liver": "肝功能" in answer,
            "audit_error": report_error,
        }
        ok = report["blocked_liver"] and report["audit_id"] and report["decision"] == "blocked" and report["has_summary"]
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()


if __name__ == "__main__":
    raise SystemExit(main())
