"""Spoken '看一下皮肤' still starts a local image capture."""

from __future__ import annotations

import os
import subprocess
import time


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "209"
    import json
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_skin_phrase_probe")
            self.answers = []
            self.captures = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/capture_request", lambda msg: self.captures.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-skin-phrase-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "209", "ROS_HOME": home, "MED_AGENT_WS": workspace})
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
        node.asr.publish(String(data="帮我看一下皮肤"))
        deadline = time.time() + 8
        while time.time() < deadline and not node.answers:
            rclpy.spin_once(node, timeout_sec=0.1)
        report = {
            "answer": node.answers[-1] if node.answers else "",
            "capture": node.captures[-1] if node.captures else "",
        }
        ok = (
            report["answer"].startswith("我准备拍摄")
            and report["capture"] == "帮我看一下皮肤"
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
