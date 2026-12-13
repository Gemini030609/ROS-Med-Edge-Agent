"""Saying 造影 blocks metformin the same way the iodinated-contrast rule does."""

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
    os.environ["ROS_DOMAIN_ID"] = "203"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = Path("/tmp/patent-contrast-home")
    runtime = home / "med_agent_runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    audit_path = runtime / "medication_reminder_audit.jsonl"
    journal_path = runtime / "reminder_wal.jsonl"
    for path in (audit_path, journal_path):
        if path.exists():
            path.unlink()
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "203", "ROS_HOME": str(home), "MED_AGENT_WS": workspace})
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    health = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node", "--ros-args",
         "-p", f"rules_path:={workspace}/src/med_agent/config/medication_safety_rules.json",
         "-p", f"audit_log_path:={home}/structured-audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("contrast_interaction_probe")
    answers = []
    cards = []
    decisions = []
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/reminder_card", lambda msg: cards.append(msg.data), 10)
    node.create_subscription(String, "/medication_safety_decision", lambda msg: decisions.append(msg.data), 10)
    speech = node.create_publisher(String, "/asr_result", 10)
    request = node.create_publisher(String, "/medication_safety_request", 10)
    prompt = "提醒我晚上八点吃二甲双胍500毫克，明天做造影"
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        speech.publish(String(data=prompt))
        request.publish(String(data=json.dumps({
            "drug": "二甲双胍", "dose_mg": 500, "frequency_per_day": 1,
            "patient": {"current_medications": ["造影"]},
        }, ensure_ascii=False)))
        deadline = time.time() + 8
        while time.time() < deadline and not (answers and decisions):
            rclpy.spin_once(node, timeout_sec=0.1)
        rows = []
        if audit_path.exists():
            for line in audit_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        journal = journal_path.read_text(encoding="utf-8") if journal_path.exists() else ""
        reason = rows[-1].get("reason", "") if rows else ""
        decision = json.loads(decisions[-1]) if decisions else {}
        decision_text = json.dumps(decision, ensure_ascii=False)
        report = {
            "answer": answers[-1] if answers else "",
            "reason": reason,
            "audit_id": rows[-1].get("audit_id") if rows else "",
            "structured_blocked": decision.get("allowed") is False,
            "violations": [item.get("message") for item in decision.get("violations", [])],
            "cards": cards,
            "journal_has_schedule": "schedule" in journal,
        }
        ok = (
            "拦住" in report["answer"]
            and "二甲双胍与含碘造影剂有相互作用" in report["reason"]
            and "暂停" in report["reason"]
            and str(report["audit_id"]).startswith("aud-voice-")
            and report["structured_blocked"]
            and len(report["violations"]) == 1
            and "暂停" in decision_text
            and "酒精" not in decision_text
            and not cards
            and not report["journal_has_schedule"]
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        for proc in (agent, health):
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
