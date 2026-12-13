"""A brand name uses the same dose and same-category shield as the generic drug."""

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
    os.environ["ROS_DOMAIN_ID"] = "232"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = Path("/tmp/patent-drug-alias-home")
    runtime = home / "med_agent_runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    audit_path = runtime / "medication_reminder_audit.jsonl"
    journal_path = runtime / "reminder_wal.jsonl"
    for path in (audit_path, journal_path):
        if path.exists():
            path.unlink()
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "232", "ROS_HOME": str(home), "MED_AGENT_WS": workspace})
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("drug_alias_probe")
    answers = []
    cards = []
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/reminder_card", lambda msg: cards.append(msg.data), 10)
    speech = node.create_publisher(String, "/asr_result", 10)
    prompts = [
        "提醒我晚上八点吃芬必得600毫克",
        "提醒我晚上八点吃芬必得200毫克和萘普生",
    ]
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        for index, prompt in enumerate(prompts, start=1):
            speech.publish(String(data=prompt))
            deadline = time.time() + 8
            while time.time() < deadline and len(answers) < index:
                rclpy.spin_once(node, timeout_sec=0.1)
        rows = []
        if audit_path.exists():
            for line in audit_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        journal = journal_path.read_text(encoding="utf-8") if journal_path.exists() else ""
        reasons = [row.get("reason", "") for row in rows]
        report = {
            "answers": answers,
            "reasons": reasons,
            "audit_ids": [row.get("audit_id") for row in rows],
            "cards": cards,
            "journal_has_schedule": "schedule" in journal,
        }
        ok = (
            len(answers) == 2
            and all("拦住" in item and "咨询医生" in item for item in answers)
            and len(reasons) == 2
            and "布洛芬单次600mg超过上限400mg" in reasons[0]
            and "NSAID" in reasons[1]
            and "萘普生" in reasons[1]
            and report["audit_ids"][0] != report["audit_ids"][1]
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
