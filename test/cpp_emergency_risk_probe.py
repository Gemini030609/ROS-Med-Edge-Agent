"""Emergency phrases that close locally also land in the semantic risk flags."""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import String


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "188"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-emergency-risk-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "188", "ROS_HOME": home, "MED_AGENT_WS": workspace})
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("cpp_emergency_risk_probe")
    answers = []
    cards = []
    traces = []
    qos = QoSProfile(depth=4, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/display_card", lambda msg: cards.append(json.loads(msg.data)), 10)
    node.create_subscription(String, "/continuity_trace", lambda msg: traces.append(json.loads(msg.data)), qos)
    speech = node.create_publisher(String, "/asr_result", 10)
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        traces.clear()
        cards.clear()
        for prompt in ("出血", "说不出话"):
            speech.publish(String(data=prompt))
            deadline = time.time() + 8
            while time.time() < deadline and not (
                any(item.get("user_text") == prompt for item in traces)
                and len(answers) >= len(cards)
                and len(cards) >= (1 if prompt == "出血" else 2)
            ):
                rclpy.spin_once(node, timeout_sec=0.1)
        by_text = {item.get("user_text"): item for item in traces if item.get("user_text") in ("出血", "说不出话")}
        titles = [item.get("title") for item in cards]
        report = {
            "bleeding_flags": by_text.get("出血", {}).get("semantic_checkpoint", {}).get("risk_flags"),
            "bleeding_tool": by_text.get("出血", {}).get("semantic_checkpoint", {}).get("tool_summary"),
            "speech_flags": by_text.get("说不出话", {}).get("semantic_checkpoint", {}).get("risk_flags"),
            "speech_tool": by_text.get("说不出话", {}).get("semantic_checkpoint", {}).get("tool_summary"),
            "titles": titles,
            "answers": answers,
        }
        ok = (
            report["bleeding_flags"] == ["出血"]
            and report["bleeding_tool"] == "紧急引导工具已闭环"
            and report["speech_flags"] == ["说不出话"]
            and report["speech_tool"] == "紧急引导工具已闭环"
            and titles == ["紧急引导", "紧急引导"]
            and all("120" in item for item in answers)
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
