"""Fast-path vital recording must publish samples and skip the model."""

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
        super().__init__("cpp_vital_fastpath_probe")
        self.samples = []
        self.answers = []
        self.create_subscription(String, "/vital_sample", lambda msg: self.samples.append(json.loads(msg.data)), 10)
        self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "162"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    env = os.environ.copy()
    env.update({"ROS_HOME": "/tmp/patent-vital-fast-home", "MED_AGENT_WS": workspace})
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args", "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        node.spin_for(2.0)
        node.asr.publish(String(data="记录血糖六点二"))
        deadline = time.time() + 8
        while time.time() < deadline and not (node.samples and node.answers):
            rclpy.spin_once(node, timeout_sec=0.1)
        glucose = node.samples[-1] if node.samples else {}
        node.samples.clear()
        node.answers.clear()
        node.asr.publish(String(data="记录心率七十二"))
        deadline = time.time() + 8
        while time.time() < deadline and not (node.samples and node.answers):
            rclpy.spin_once(node, timeout_sec=0.1)
        heart = node.samples[-1] if node.samples else {}
        report = {
            "glucose": glucose.get("value"),
            "heart": heart.get("value"),
            "heart_answer": node.answers[-1] if node.answers else "",
        }
        ok = (glucose.get("metric") == "glucose" and abs(float(glucose.get("value") or 0) - 6.2) < 0.01
              and heart.get("metric") == "heart_rate" and abs(float(heart.get("value") or 0) - 72) < 0.01
              and "已记录心率" in report["heart_answer"])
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
