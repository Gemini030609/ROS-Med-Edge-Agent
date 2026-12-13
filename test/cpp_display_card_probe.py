"""Low-confidence answers shorten speech and publish a display card."""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

ANSWER = "这是一段用于低置信度门控的说明，内容只根据现有资料整理，需要结合医生意见理解。"


class Probe(Node):
    def __init__(self) -> None:
        super().__init__("cpp_display_card_probe")
        self.cards = []
        self.answers = []
        self.speech = []
        self.create_subscription(String, "/display_card", lambda msg: self.cards.append(json.loads(msg.data)), 10)
        self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
        self.create_subscription(String, "/tts_text_input", lambda msg: self.speech.append(msg.data), 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "170"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    env = os.environ.copy()
    env.update({"ROS_HOME": "/tmp/patent-display-card-home", "MED_AGENT_WS": workspace})
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "rag_enabled:=false",
         "-p", "power_apply:=false",
         "-p", "network_quality:=offline",
         "-p", "stream_enabled:=false",
         "-p", "debug_local_answer:=" + ANSWER],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        node.spin_for(2.0)
        node.asr.publish(String(data="今天适合散步吗"))
        deadline = time.time() + 8
        while time.time() < deadline and not (node.cards and node.answers and node.speech):
            rclpy.spin_once(node, timeout_sec=0.1)
        card = node.cards[-1] if node.cards else {}
        display = node.answers[-1] if node.answers else ""
        spoken = node.speech[-1] if node.speech else ""
        report = {
            "scene": card.get("scene"),
            "low_confidence": card.get("low_confidence"),
            "speech_shorter": len(spoken) < len(display),
            "disclaimer": "仅供参考" in spoken,
            "display_full": ANSWER in display,
            "card_matches_speech": card.get("speech") == spoken,
        }
        ok = (card.get("scene") == "home_care"
              and card.get("low_confidence") is True
              and report["speech_shorter"]
              and report["disclaimer"]
              and report["display_full"]
              and report["card_matches_speech"])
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
