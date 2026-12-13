"""Exercise privacy hard routing and cloud sanitization through ROS AgentNode."""

import json
import os
from pathlib import Path
import tempfile
import time

import rclpy
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode
from utils.cerebellum import FastLoopResult
from utils.cerebrum import CerebrumResult


CRITICAL = "请综合分析我的手机号13800000000和皮肤图像 /tmp/synthetic-skin.jpg"
GENERALIZED = "请对比分析本周血压135/85与上周的变化"


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-privacy-ros-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=[
            "--ros-args", "-p", "rag_enabled:=false",
            "-p", "long_memory_enabled:=false",
            "-p", "power_l2_enabled:=false",
            "-p", "stream_enabled:=false",
            "-p", "cascade_enabled:=true",
        ])
        agent = AgentNode()
        observer = Node("privacy_boundary_observer")
        seen = {"route": [], "sources": [], "done": [], "text": []}
        calls = []

        for topic, key in [
            ("/edge_route_decision", "route"),
            ("/rag_sources", "sources"),
            ("/task_done", "done"),
            ("/text_response", "text"),
        ]:
            observer.create_subscription(
                String, topic, lambda msg, name=key: seen[name].append(msg.data), 10)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        agent.edge.decide = lambda: {
            "network_quality": "excellent", "network_status": "online",
            "streaming_mode": False, "model_tier": "local_small",
            "rag_top_k": 0, "graph_enabled": False,
            "max_history_turns": 2, "max_tokens": 64,
            "resource_level": "normal", "memory_available_mb": 2048,
            "latency_ms": 100,
        }
        agent.cerebellum.fast_loop = lambda text, **kwargs: FastLoopResult(
            handled=False, intent="general_chat", actions=[], agent_result={})
        agent.agent._build_context = lambda text: ""

        def capture_reason(messages, *, backend, **kwargs):
            calls.append({"backend": backend, "messages": messages})
            return CerebrumResult(text="请参考本地记录并咨询医生。", backend=backend)

        agent.cerebrum.reason = capture_reason
        executor = MultiThreadedExecutor(num_threads=3)
        executor.add_node(agent)
        executor.add_node(observer)
        try:
            for _ in range(10):
                executor.spin_once(timeout_sec=0.1)
            outcomes = []
            for question in (CRITICAL, GENERALIZED):
                before = {key: len(value) for key, value in seen.items()}
                call_start = len(calls)
                publisher.publish(String(data=question))
                deadline = time.monotonic() + 15
                while len(seen["done"]) == before["done"] and time.monotonic() < deadline:
                    executor.spin_once(timeout_sec=0.1)
                for _ in range(6):
                    executor.spin_once(timeout_sec=0.05)
                if agent._stream_thread is not None:
                    agent._stream_thread.join(timeout=2)
                route_items = seen["route"][before["route"]:]
                source_items = seen["sources"][before["sources"]:]
                outcomes.append({
                    "route": json.loads(route_items[-1]) if route_items else {},
                    "sources": json.loads(source_items[-1]) if source_items else {},
                    "done": len(seen["done"]) - before["done"],
                    "text_present": len(seen["text"]) > before["text"],
                    "generator_calls": calls[call_start:],
                })

            critical, generalized = outcomes
            cloud_calls = [call for call in generalized["generator_calls"]
                           if call["backend"] == "cloud"]
            cloud_payload = json.dumps(cloud_calls, ensure_ascii=False)
            result = {
                "device": "192.168.0.100",
                "test": "ROS privacy hard gate and sanitized cloud payload",
                "critical_route": critical["route"],
                "critical_generator_backends": [c["backend"] for c in critical["generator_calls"]],
                "critical_done": critical["done"],
                "generalized_route": generalized["route"],
                "generalized_generator_backends": [c["backend"] for c in generalized["generator_calls"]],
                "generalized_done": generalized["done"],
                "raw_phone_in_cloud_payload": "13800000000" in cloud_payload,
                "raw_media_path_in_cloud_payload": "/tmp/synthetic-skin.jpg" in cloud_payload,
                "raw_bp_in_cloud_payload": "135/85" in cloud_payload,
                "bp_generalized_in_cloud_payload": "血压" in cloud_payload and "区间" in cloud_payload,
                "cloud_payload_chars": len(cloud_payload),
                "scope": "Synthetic private inputs and injected generators; ROS routing and sanitizer exercised without an API call",
            }
            result["passed"] = (
                critical["route"].get("target") == "local"
                and critical["route"].get("force_local") is True
                and result["critical_generator_backends"] == ["local"]
                and generalized["route"].get("target") == "cloud"
                and result["generalized_generator_backends"] == ["cloud"]
                and critical["done"] == generalized["done"] == 1
                and not result["raw_phone_in_cloud_payload"]
                and not result["raw_media_path_in_cloud_payload"]
                and not result["raw_bp_in_cloud_payload"]
                and result["bp_generalized_in_cloud_payload"]
            )
            Path(__file__).with_name("jetson_ros_privacy_boundary_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print("ROS_PRIVACY_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not result["passed"]:
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(agent)
            observer.destroy_node()
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
