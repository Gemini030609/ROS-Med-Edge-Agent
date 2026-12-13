"""Device self-check is a local tool: no model, log, and a display card."""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import String


class Probe(Node):
    def __init__(self) -> None:
        super().__init__("cpp_device_check_probe")
        self.answers = []
        self.cards = []
        self.traces = []
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
        self.create_subscription(String, "/display_card", lambda msg: self.cards.append(json.loads(msg.data)), 10)
        self.create_subscription(String, "/continuity_trace", lambda msg: self.traces.append(json.loads(msg.data)), qos)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "174"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    env = os.environ.copy()
    env.update({"ROS_HOME": "/tmp/patent-device-check-home", "MED_AGENT_WS": workspace})
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args", "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        node.spin_for(2.0)
        started = time.monotonic()
        node.asr.publish(String(data="设备自检"))
        deadline = time.time() + 8
        while time.time() < deadline and not (node.answers and node.cards):
            rclpy.spin_once(node, timeout_sec=0.1)
        node.spin_for(0.4)
        answer = node.answers[-1] if node.answers else ""
        card = next((item for item in reversed(node.cards) if item.get("kind") == "device_check"), {})
        trace = next((item for item in reversed(node.traces) if item.get("intent") == "device_check"), {})
        elapsed = round((time.monotonic() - started) * 1000, 1)
        report = {
            "elapsed_ms": elapsed,
            "answer": answer,
            "card_title": card.get("title"),
            "tool": trace.get("semantic_checkpoint", {}).get("tool_summary"),
            "phase": trace.get("saga_phase"),
        }
        ok = (elapsed < 2000 and "jetson-orin-nano" in answer and "home_care" in answer
              and card.get("title") == "设备自检"
              and report["tool"] == "设备自检工具已闭环"
              and report["phase"] == "complete")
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
