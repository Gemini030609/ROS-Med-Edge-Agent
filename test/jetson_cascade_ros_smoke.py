"""Verify cascade escalation on the deployed ROS Agent topic path."""

import json
import os
from pathlib import Path
import tempfile
import time

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode
from utils.cerebrum import CerebrumResult
from utils.dynamic_router import RouteDecision


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-cascade-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=["--ros-args", "-p", "rag_enabled:=false",
                         "-p", "long_memory_enabled:=false",
                         "-p", "power_l2_enabled:=false", "-p", "cascade_enabled:=true"])
        agent = AgentNode()
        observer = Node("cascade_ros_observer")
        seen = {"text": [], "speech": [], "route": [], "sources": [], "done": []}
        observer.create_subscription(String, "/text_response", lambda m: seen["text"].append(m.data), 10)
        observer.create_subscription(String, "/tts_sentence_input", lambda m: seen["speech"].append(m.data), 20)
        observer.create_subscription(String, "/edge_route_decision", lambda m: seen["route"].append(m.data), 10)
        observer.create_subscription(String, "/rag_sources", lambda m: seen["sources"].append(m.data), 10)
        observer.create_subscription(String, "/task_done", lambda m: seen["done"].append(m.data), 10)
        publisher = observer.create_publisher(String, "/asr_result", 10)

        agent.edge.decide = lambda: {
            "network_quality": "excellent", "streaming_mode": True,
            "max_tokens": 96, "latency_ms": 100, "rag_top_k": 0,
            "max_history_turns": 0, "model_tier": "local_small",
        }
        agent.cerebellum._build_context = lambda *args: (
            "依据证据回答", "", [], {"confidence": "high", "confidence_score": 0.9}
        )
        agent.router.route = lambda **kwargs: RouteDecision(
            target="local", reason="test", complexity="simple", complexity_score=0.1,
            privacy_level="low", network_quality="excellent", require_sanitize=False,
            allow_cloud=True, force_local=False,
        )
        agent.model_client.switch_model_tier = lambda tier: True
        calls = []

        def reason(messages, *, backend, **kwargs):
            calls.append(backend)
            return CerebrumResult(
                text="建议停药。" if backend == "local" else "请咨询医生或药师。",
                backend=backend,
            )

        agent.cerebrum.reason = reason
        executor = SingleThreadedExecutor()
        executor.add_node(agent)
        executor.add_node(observer)
        try:
            for _ in range(10):
                executor.spin_once(timeout_sec=0.1)
            publisher.publish(String(data="请说明日常用药注意事项"))
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and not seen["done"]:
                executor.spin_once(timeout_sec=0.1)
            for _ in range(8):
                executor.spin_once(timeout_sec=0.05)
            route = json.loads(seen["route"][-1]) if seen["route"] else {}
            sources = json.loads(seen["sources"][-1]) if seen["sources"] else {}
            result = {
                "device": "192.168.0.100",
                "test": "ROS cascade escalation with injected generators",
                "generator_calls": calls,
                "route_target": route.get("target"),
                "backend_used": sources.get("execution_target"),
                "task_done": bool(seen["done"]),
                "safe_text_received": any("咨询医生或药师" in text for text in seen["text"]),
                "unsafe_speech_received": any("建议停药" in text for text in seen["speech"]),
                "scope": "Injected model answers and excellent-network QoS; no live API call",
            }
            Path(__file__).with_name("jetson_cascade_ros_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print("CASCADE_ROS_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not (result["generator_calls"] == ["local", "cloud"]
                    and result["route_target"] == "cloud"
                    and result["backend_used"] == "cloud"
                    and result["task_done"] and result["safe_text_received"]
                    and not result["unsafe_speech_received"]):
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(agent)
            observer.destroy_node()
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
