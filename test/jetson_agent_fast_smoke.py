"""Exercise the staged AgentNode fast loop through ROS topics."""

import json
import time

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode


def main():
    rclpy.init(args=["--ros-args", "-p", "rag_enabled:=true", "-p", "power_l2_enabled:=false"])
    agent = AgentNode()
    observer = Node("agent_fast_smoke")
    seen = {"text": [], "tts": [], "done": []}
    observer.create_subscription(String, "/text_response", lambda m: seen["text"].append(m.data), 10)
    observer.create_subscription(String, "/tts_sentence_input", lambda m: seen["tts"].append(m.data), 10)
    observer.create_subscription(String, "/task_done", lambda m: seen["done"].append(m.data), 10)
    pub = observer.create_publisher(String, "/asr_result", 10)
    executor = SingleThreadedExecutor()
    executor.add_node(agent)
    executor.add_node(observer)
    try:
        started = time.monotonic()
        while time.monotonic() - started < 1:
            executor.spin_once(timeout_sec=0.1)
        pub.publish(String(data="提醒我晚上八点吃药"))
        while not seen["done"] and time.monotonic() - started < 15:
            executor.spin_once(timeout_sec=0.2)
        if not seen["done"]:
            raise RuntimeError("Agent did not complete fast-loop request")
        result = {
            "done": seen["done"],
            "text": seen["text"],
            "tts": seen["tts"],
            "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
            "kb_dir": agent.knowledge_base.kb_dir if agent.knowledge_base else None,
            "graph_loaded": bool(agent.knowledge_base and agent.knowledge_base._knowledge_graph),
        }
        print(json.dumps(result, ensure_ascii=False))
        if not result["text"] or not result["graph_loaded"]:
            raise RuntimeError("Missing text response or graph")
    finally:
        executor.remove_node(observer)
        executor.remove_node(agent)
        observer.destroy_node()
        agent.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
