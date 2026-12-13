"""Emergency guidance and skin capture close locally and enter the append-only log."""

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
        super().__init__("cpp_fast_log_probe")
        self.answers = []
        self.traces = []
        self.captures = []
        self.cards = []
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
        self.create_subscription(String, "/continuity_trace", lambda msg: self.traces.append(json.loads(msg.data)), qos)
        self.create_subscription(String, "/capture_request", lambda msg: self.captures.append(msg.data), 10)
        self.create_subscription(String, "/display_card", lambda msg: self.cards.append(json.loads(msg.data)), 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "169"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    env = os.environ.copy()
    env.update({"ROS_HOME": "/tmp/patent-fast-log-home", "MED_AGENT_WS": workspace})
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
        node.asr.publish(String(data="我胸口胸痛"))
        deadline = time.time() + 8
        while time.time() < deadline and not (
                node.answers
                and any(item.get("intent") == "emergency" for item in node.traces)
                and any(item.get("kind") == "emergency" for item in node.cards)):
            rclpy.spin_once(node, timeout_sec=0.1)
        emergency_ms = round((time.monotonic() - started) * 1000, 1)
        emergency_trace = next((item for item in reversed(node.traces)
                                if item.get("intent") == "emergency"), {})
        emergency_answer = node.answers[-1] if node.answers else ""
        node.answers.clear()
        node.asr.publish(String(data="帮我看皮肤红疹"))
        deadline = time.time() + 8
        while time.time() < deadline and not (node.answers and node.captures):
            rclpy.spin_once(node, timeout_sec=0.1)
        node.spin_for(1.0)
        skin_trace = next((item for item in reversed(node.traces) if item.get("intent") == "skin_check"),
                          node.traces[-1] if node.traces else {})
        report = {
            "emergency_ms": emergency_ms,
            "emergency_answer": emergency_answer,
            "emergency_intent": emergency_trace.get("intent"),
            "emergency_phase": emergency_trace.get("saga_phase"),
            "skin_intent": skin_trace.get("intent"),
            "skin_phase": skin_trace.get("saga_phase"),
            "capture": bool(node.captures),
            "emergency_card": next((item.get("title") for item in node.cards if item.get("kind") == "emergency"), ""),
        }
        # The second answer replaced the list after clear, so read the latest.
        report["skin_answer"] = node.answers[-1] if node.answers else ""
        # Emergency answer was cleared. Re-read is impossible. Keep it before clear.
        ok = (emergency_trace.get("intent") == "emergency"
              and emergency_trace.get("saga_phase") == "complete"
              and emergency_ms < 2000
              and "120" in emergency_answer
              and skin_trace.get("intent") == "skin_check"
              and skin_trace.get("saga_phase") == "complete"
              and node.captures
              and report["emergency_card"] == "紧急引导"
              and "拍摄" in report["skin_answer"])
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
