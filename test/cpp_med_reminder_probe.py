"""An ordinary medication reminder is stored on device and shown as a card."""

from __future__ import annotations

import json
import os
import subprocess
import time


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "197"
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_med_reminder_probe")
            self.answers = []
            self.cards = []
            self.hitl = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/reminder_card", lambda msg: self.cards.append(msg.data), 10)
            self.create_subscription(String, "/hitl_approval_request", lambda msg: self.hitl.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-med-reminder-home2"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "197", "ROS_HOME": home, "MED_AGENT_WS": workspace})
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args", "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.asr.publish(String(data="提醒我晚上八点吃降压药"))
        deadline = time.time() + 8
        while time.time() < deadline and not (node.answers and node.cards):
            rclpy.spin_once(node, timeout_sec=0.1)
        card = json.loads(node.cards[-1]) if node.cards else {}
        journal = os.path.join(home, "med_agent_runtime", "reminder_wal.jsonl")
        journal_text = open(journal, encoding="utf-8").read() if os.path.exists(journal) else ""
        report = {
            "answer": node.answers[-1] if node.answers else "",
            "title": card.get("title"),
            "time": card.get("time"),
            "description": card.get("description"),
            "leaves_device": card.get("leaves_device"),
            "logged": "降压药" in journal_text or "\\u964d\\u538b\\u836f" in journal_text,
            "hitl": len(node.hitl),
        }
        ok = (
            report["answer"] == "已设置每天 20:00 的提醒。"
            and report["title"] == "用药提醒"
            and report["time"] == "20:00"
            and report["description"] == "提醒我晚上八点吃降压药"
            and report["leaves_device"] is False
            and report["logged"]
            and report["hitl"] == 0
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
