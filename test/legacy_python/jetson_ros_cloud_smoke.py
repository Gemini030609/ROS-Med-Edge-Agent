"""One isolated live DeepSeek turn through the installed ROS AgentNode."""

import json
import os
from pathlib import Path
import sys
import tempfile
import time

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode
from utils.agent_core import AgentCore
from utils.dynamic_router import DynamicRouter
from utils.privacy_barrier import PrivacyBarrier


QUESTION = (
    "请对照说明连续一周作息、步行和压力管理的变化趋势，"
    "并解释这些因素之间可能存在的关系，再列出三个观察重点。"
)


def main():
    real_network = "--real-network" in sys.argv[1:]
    if "--route-only" in sys.argv[1:]:
        core = AgentCore(logger=None)
        fast = core.process(QUESTION)
        route = DynamicRouter(PrivacyBarrier()).route(
            user_text=QUESTION, intent=fast["intent"], actions=fast["actions"],
            network_quality="good", context_text=fast.get("context_extra") or "",
        )
        print(json.dumps({
            "intent": fast["intent"], "actions": fast["actions"],
            "target": route.target, "complexity_score": route.complexity_score,
        }, ensure_ascii=False))
        if route.target != "cloud":
            raise SystemExit(1)
        return

    key = sys.stdin.readline().strip()
    if not key:
        raise SystemExit("missing API key")
    os.environ["DEEPSEEK_API_KEY"] = key
    with tempfile.TemporaryDirectory(prefix="med-agent-ros-cloud-") as ros_home:
        os.environ["ROS_HOME"] = ros_home
        rclpy.init(args=[
            "--ros-args", "-p", "rag_enabled:=false",
            "-p", "power_l2_enabled:=false", "-p", "stream_enabled:=false",
        ])
        agent = AgentNode()
        observer = Node("ros_cloud_smoke")
        seen = {"text": [], "route": [], "sources": [], "done": []}
        observer.create_subscription(
            String, "/text_response", lambda m: seen["text"].append(m.data), 10)
        observer.create_subscription(
            String, "/edge_route_decision", lambda m: seen["route"].append(m.data), 10)
        observer.create_subscription(
            String, "/rag_sources", lambda m: seen["sources"].append(m.data), 10)
        observer.create_subscription(
            String, "/task_done", lambda m: seen["done"].append(m.data), 10)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        executor = SingleThreadedExecutor()
        executor.add_node(agent)
        executor.add_node(observer)
        try:
            if real_network:
                agent.network_monitor._probe()
                decide = agent.edge.decide

                def bounded_decide():
                    decision = decide()
                    decision["max_tokens"] = min(decision["max_tokens"], 96)
                    return decision

                agent.edge.decide = bounded_decide
                observed_qos = bounded_decide()
            else:
                # Legacy comparison path uses a fixed network condition.
                agent.edge.decide = lambda: {
                    "network_quality": "good", "network_status": "online",
                    "streaming_mode": False, "model_tier": "local_small",
                    "rag_top_k": 0, "graph_enabled": False,
                    "max_history_turns": 0, "max_tokens": 96,
                    "resource_level": "normal", "memory_available_mb": 2048,
                    "latency_ms": 100,
                }
                observed_qos = agent.edge.decide()
            started = time.monotonic()
            while time.monotonic() - started < 1:
                executor.spin_once(timeout_sec=0.1)
            publisher.publish(String(data=QUESTION))
            while not seen["done"] and time.monotonic() - started < 60:
                executor.spin_once(timeout_sec=0.2)
            for _ in range(10):
                executor.spin_once(timeout_sec=0.05)
            route = json.loads(seen["route"][-1]) if seen["route"] else {}
            sources = json.loads(seen["sources"][-1]) if seen["sources"] else {}
            result = {
                "device": "192.168.0.100",
                "test": "live ROS AgentNode cloud turn via temporary host relay",
                "route_target": route.get("target"),
                "backend_used": sources.get("execution_target"),
                "task_status": (sources.get("state_sync") or {}).get("task_status"),
                "done": bool(seen["done"]),
                "answer_present": bool(seen["text"]),
                "answer_excerpt": seen["text"][-1][:240] if seen["text"] else "",
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                "network_condition": (
                    "temporary SSH relay; measured provider reachability"
                    if real_network else "temporary SSH relay; test-only QoS override"),
                "network_quality": observed_qos["network_quality"],
                "network_latency_ms": observed_qos["latency_ms"],
                "generation_limit_tokens": observed_qos["max_tokens"],
                "api_key_recorded": False,
            }
            if real_network:
                Path(__file__).with_name("jetson_ros_cloud_unforced_result.json").write_text(
                    json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            print("ROS_CLOUD_RESULT=" + json.dumps(result, ensure_ascii=False))
            if not (result["done"] and result["answer_present"]
                    and result["route_target"] == "cloud"
                    and result["backend_used"] == "cloud"):
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(agent)
            observer.destroy_node()
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
