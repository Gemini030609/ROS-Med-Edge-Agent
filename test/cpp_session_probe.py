"""ASR utterances carry a session id into the continuity log."""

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
        super().__init__("cpp_session_probe")
        self.traces = []
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.create_subscription(String, "/continuity_trace", lambda msg: self.traces.append(json.loads(msg.data)), qos)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "171"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    env = os.environ.copy()
    env.update({"ROS_HOME": "/tmp/patent-session-home", "MED_AGENT_WS": workspace})
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args", "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        node.spin_for(2.0)
        node.asr.publish(String(data=json.dumps({
            "text": "我胸口胸痛",
            "session_id": "sess-probe-171",
        }, ensure_ascii=False)))
        deadline = time.time() + 8
        while time.time() < deadline and not any(item.get("session_id") == "sess-probe-171" for item in node.traces):
            rclpy.spin_once(node, timeout_sec=0.1)
        trace = next((item for item in reversed(node.traces) if item.get("session_id") == "sess-probe-171"), {})
        report = {
            "session_id": trace.get("session_id"),
            "intent": trace.get("intent"),
            "phase": trace.get("saga_phase"),
        }
        ok = report["session_id"] == "sess-probe-171" and report["intent"] == "emergency" and report["phase"] == "complete"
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
