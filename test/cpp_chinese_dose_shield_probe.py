"""The medication shield reads a spoken Chinese dose, not only Arabic digits."""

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
    os.environ["ROS_DOMAIN_ID"] = "227"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = Path("/tmp/patent-chinese-dose-shield-home")
    runtime = home / "med_agent_runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    audit_path = runtime / "medication_reminder_audit.jsonl"
    journal_path = runtime / "reminder_wal.jsonl"
    for path in (audit_path, journal_path):
        if path.exists():
            path.unlink()
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "227", "ROS_HOME": str(home), "MED_AGENT_WS": workspace})
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("chinese_dose_shield_probe")
    answers = []
    cards = []
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/reminder_card", lambda msg: cards.append(msg.data), 10)
    speech = node.create_publisher(String, "/asr_result", 10)
    prompts = [
        "提醒我晚上八点吃布洛芬四百毫克，一天四次",
        "提醒我晚上八点吃布洛芬二百毫克",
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
        # The reminder card follows the answer on a separate topic; drain it
        # before reading so a late DDS delivery does not fail the probe.
        deadline = time.time() + 2
        while time.time() < deadline and not cards:
            rclpy.spin_once(node, timeout_sec=0.1)
        rows = []
        if audit_path.exists():
            for line in audit_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        parsed_cards = [json.loads(item) for item in cards]
        report = {
            "answers": answers,
            "reasons": [row.get("reason") for row in rows],
            "cards": [item.get("title") for item in parsed_cards],
            "description": parsed_cards[-1].get("description") if parsed_cards else "",
        }
        ok = (
            len(answers) == 2
            and "拦住" in answers[0]
            and report["reasons"] == ["布洛芬每日1600mg超过上限1200mg"]
            and "已设置每天 20:00" in answers[1]
            and report["cards"] == ["用药提醒"]
            and "二百毫克" in report["description"]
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
