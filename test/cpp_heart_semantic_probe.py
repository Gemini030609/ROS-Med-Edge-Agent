"""Spoken heart rate is stored as a generalized trend."""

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
    os.environ["ROS_DOMAIN_ID"] = "212"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-heart-semantic-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "212", "ROS_HOME": home, "MED_AGENT_WS": workspace})
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("heart_semantic_probe")
    answers = []
    traces = []
    qos = QoSProfile(depth=8, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/continuity_trace", lambda msg: traces.append(msg.data), qos)
    speech = node.create_publisher(String, "/asr_result", 10)
    prompts = ["记录心率七十二", "记录心率一百一十"]
    expected_text = ["记录心率72", "记录心率110"]
    expected_entities = [["心率趋势:大致正常"], ["心率趋势:偏高"]]
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        traces.clear()
        entities = []
        for index, prompt in enumerate(prompts, start=1):
            speech.publish(String(data=prompt))
            matched = None
            deadline = time.time() + 8
            while time.time() < deadline and (matched is None or len(answers) < index):
                rclpy.spin_once(node, timeout_sec=0.1)
                for raw in reversed(traces):
                    parsed = json.loads(raw)
                    if parsed.get("user_text") == expected_text[index - 1]:
                        matched = parsed.get("semantic_checkpoint", {}).get("entities_generalized", [])
                        break
            entities.append(matched or [])
        report = {"answers": answers, "entities": entities}
        ok = answers[:2] == ["已记录心率 72。", "已记录心率 110。"] and entities == expected_entities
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
