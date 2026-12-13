"""Voice reminders must apply age limits and keep pregnancy separate from lactation."""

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
        super().__init__("cpp_population_shield_probe")
        self.answers = []
        self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)

    def ask(self, text: str) -> str:
        before = len(self.answers)
        self.asr.publish(String(data=text))
        deadline = time.time() + 8
        while time.time() < deadline and len(self.answers) == before:
            rclpy.spin_once(self, timeout_sec=0.1)
        return self.answers[-1] if len(self.answers) > before else ""


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "180"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-population-shield-home"
    os.makedirs(home, exist_ok=True)
    audit_dir = os.path.join(home, "med_agent_runtime")
    os.makedirs(audit_dir, exist_ok=True)
    for name in ("medication_reminder_audit.jsonl", "reminder_wal.jsonl"):
        path = os.path.join(audit_dir, name)
        if os.path.exists(path):
            os.unlink(path)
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
        age = node.ask("提醒我晚上八点吃布洛芬200mg，十七岁")
        lactation = node.ask("提醒我晚上八点吃布洛芬200mg，正在哺乳")
        pregnancy = node.ask("提醒我晚上八点吃氨氯地平5mg，怀孕了")
        audit_path = os.path.join(home, "med_agent_runtime", "medication_reminder_audit.jsonl")
        rows = []
        if os.path.exists(audit_path):
            for line in open(audit_path, encoding="utf-8"):
                if line.strip():
                    rows.append(json.loads(line))
        report = {
            "age": age,
            "lactation": lactation,
            "pregnancy": pregnancy,
            "audit_count": len(rows),
            "decisions": [row.get("decision") for row in rows],
        }
        ok = (
            "17岁" in age and "低于规则允许的18岁" in age
            and "缺少哺乳期规则" in lactation
            and "妊娠" not in lactation
            and "缺少妊娠期规则" in pregnancy
            and report["audit_count"] == 3
            and report["decisions"] == ["blocked", "blocked", "blocked"]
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
