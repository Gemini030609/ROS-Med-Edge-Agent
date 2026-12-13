"""Spoken medication reminders stop for allergy and kidney disease, each with its own audit id."""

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
    os.environ["ROS_DOMAIN_ID"] = "230"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = Path("/tmp/patent-voice-shield-home")
    runtime = home / "med_agent_runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    audit_path = runtime / "medication_reminder_audit.jsonl"
    journal_path = runtime / "reminder_wal.jsonl"
    for path in (audit_path, journal_path):
        if path.exists():
            path.unlink()
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "230", "ROS_HOME": str(home), "MED_AGENT_WS": workspace})
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("voice_shield_audit_probe")
    answers = []
    cards = []
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/reminder_card", lambda msg: cards.append(msg.data), 10)
    speech = node.create_publisher(String, "/asr_result", 10)
    prompts = [
        "提醒我晚上八点吃布洛芬二百毫克，对布洛芬过敏",
        "提醒我晚上八点吃二甲双胍五百毫克，肾功能不全",
    ]
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        for prompt in prompts:
            speech.publish(String(data=prompt))
            deadline = time.time() + 8
            while time.time() < deadline and len(answers) < prompts.index(prompt) + 1:
                rclpy.spin_once(node, timeout_sec=0.1)
        rows = []
        if audit_path.exists():
            for line in audit_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        journal = journal_path.read_text(encoding="utf-8") if journal_path.exists() else ""
        ids = [row.get("audit_id", "") for row in rows]
        report = {
            "answers": answers,
            "cards": cards,
            "audit_ids": ids,
            "decisions": [row.get("decision") for row in rows],
            "summaries": [row.get("summary") for row in rows],
            "reasons": [row.get("reason") for row in rows],
            "journal_has_schedule": "schedule" in journal,
        }
        ok = (
            len(answers) == 2
            and all("拦住" in item and "咨询医生" in item for item in answers)
            and "过敏" in answers[0]
            and "肾功能不全" in answers[1]
            and len(ids) == 2
            and ids[0] != ids[1]
            and all(item.startswith("aud-voice-") for item in ids)
            and report["decisions"] == ["blocked", "blocked"]
            and report["summaries"] == prompts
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
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()


if __name__ == "__main__":
    raise SystemExit(main())
