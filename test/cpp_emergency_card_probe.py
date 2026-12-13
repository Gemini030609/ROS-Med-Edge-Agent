"""Chest pain closes locally, records the risk flag, and shows an on-device card."""

from __future__ import annotations

import json
import os
import subprocess
import time


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "219"
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_emergency_card_probe")
            self.answers = []
            self.cards = []
            self.traces = []
            qos = QoSProfile(depth=10, reliability=ReliabilityPolicy.RELIABLE,
                             durability=DurabilityPolicy.TRANSIENT_LOCAL)
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/display_card", lambda msg: self.cards.append(msg.data), 10)
            self.create_subscription(String, "/continuity_trace", lambda msg: self.traces.append(msg.data), qos)
            self.asr = self.create_publisher(String, "/asr_result", 10)

    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-emergency-card-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "219", "ROS_HOME": home, "MED_AGENT_WS": workspace})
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
        node.traces.clear()
        node.asr.publish(String(data="我胸口胸痛"))
        deadline = time.time() + 8
        while time.time() < deadline and not (node.answers and node.cards and node.traces):
            rclpy.spin_once(node, timeout_sec=0.1)
        card = json.loads(node.cards[-1]) if node.cards else {}
        trace = json.loads(node.traces[-1]) if node.traces else {}
        semantic = trace.get("semantic_checkpoint", {})
        flags = semantic.get("risk_flags", [])
        report = {
            "answer": node.answers[-1] if node.answers else "",
            "title": card.get("title"),
            "leaves_device": card.get("leaves_device"),
            "tool": semantic.get("tool_summary"),
            "flags": flags,
            "trace_keys": sorted(trace.keys()),
        }
        ok = (
            "120" in report["answer"]
            and report["title"] == "紧急引导"
            and report["leaves_device"] is False
            and report["tool"] == "紧急引导工具已闭环"
            and "胸痛" in flags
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
