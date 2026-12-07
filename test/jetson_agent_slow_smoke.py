"""Exercise the staged AgentNode RAG slow loop using a local llama-server."""

import json
import time

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode


def main():
    rclpy.init(args=["--ros-args", "-p", "rag_enabled:=true",
                     "-p", "enable_cloud_routing:=false", "-p", "power_l2_enabled:=false"])
    agent = AgentNode()
    observer = Node("agent_slow_smoke")
    seen = {"text": [], "sources": [], "done": [], "route": []}
    observer.create_subscription(String, "/text_response", lambda m: seen["text"].append(m.data), 10)
    observer.create_subscription(String, "/rag_sources", lambda m: seen["sources"].append(m.data), 10)
    observer.create_subscription(String, "/task_done", lambda m: seen["done"].append(m.data), 10)
    observer.create_subscription(String, "/edge_route_decision", lambda m: seen["route"].append(m.data), 10)
    pub = observer.create_publisher(String, "/asr_result", 10)
    executor = SingleThreadedExecutor()
    executor.add_node(agent)
    executor.add_node(observer)
    try:
        started = time.monotonic()
        while time.monotonic() - started < 1:
            executor.spin_once(timeout_sec=0.1)
        pub.publish(String(data="高血压患者通常有哪些症状？"))
        while not seen["done"] and time.monotonic() - started < 75:
            executor.spin_once(timeout_sec=0.2)
        for _ in range(10):
            executor.spin_once(timeout_sec=0.05)
        result = {
            "done": bool(seen["done"]),
            "text": seen["text"][-1][:300] if seen["text"] else "",
            "source_count": len(json.loads(seen["sources"][-1]).get("sources", [])) if seen["sources"] else 0,
            "graph_match_count": len(agent.knowledge_base._last_graph_results) if agent.knowledge_base else 0,
            "route": json.loads(seen["route"][-1]).get("target") if seen["route"] else None,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
        }
        print(json.dumps(result, ensure_ascii=False))
        if not result["done"] or not result["text"] or not result["source_count"] or not result["graph_match_count"]:
            raise RuntimeError("Slow loop did not produce answer with document and graph evidence")
    finally:
        executor.remove_node(observer)
        executor.remove_node(agent)
        observer.destroy_node()
        agent.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
