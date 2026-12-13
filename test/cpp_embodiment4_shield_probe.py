"""Embodiment 4: one reminder keeps every blocking reason, not only the first."""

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
    os.environ["ROS_DOMAIN_ID"] = "198"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = Path("/tmp/patent-embodiment4-home")
    runtime = home / "med_agent_runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    audit_path = runtime / "medication_reminder_audit.jsonl"
    journal_path = runtime / "reminder_wal.jsonl"
    for path in (audit_path, journal_path):
        if path.exists():
            path.unlink()
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "198", "ROS_HOME": str(home), "MED_AGENT_WS": workspace})
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("embodiment4_shield_probe")
    answers = []
    cards = []
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/reminder_card", lambda msg: cards.append(msg.data), 10)
    speech = node.create_publisher(String, "/asr_result", 10)
    prompt = "提醒我晚上八点吃布洛芬600mg，每日三次，在服阿司匹林，既往胃溃疡"
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        speech.publish(String(data=prompt))
        deadline = time.time() + 8
        while time.time() < deadline and not answers:
            rclpy.spin_once(node, timeout_sec=0.1)
        rows = []
        if audit_path.exists():
            for line in audit_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        reason = rows[-1].get("reason", "") if rows else ""
        answer = answers[-1] if answers else ""
        journal = journal_path.read_text(encoding="utf-8") if journal_path.exists() else ""
        report = {
            "answer": answer,
            "reason": reason,
            "cards": cards,
            "audit_id": rows[-1].get("audit_id") if rows else "",
            "journal": journal,
        }
        ok = (
            "拦住" in answer
            and "单次600mg超过上限400mg" in answer
            and "每日1800mg超过上限1200mg" in answer
            and "阿司匹林" in answer
            and "胃肠道出血" in answer
            and "胃溃疡" in answer
            and cards == []
            and "schedule" not in journal
            and report["audit_id"] == "aud-voice-1"
            and "单次600mg超过上限400mg" in reason
            and "每日1800mg超过上限1200mg" in reason
            and "阿司匹林" in reason
            and "胃溃疡" in reason
        )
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
