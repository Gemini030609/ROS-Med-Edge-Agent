"""Exercise a ROS cloud interruption with real on-device local continuation."""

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


QUESTION = (
    "请对照说明连续一周作息、步行和压力管理的变化趋势，"
    "并解释这些因素之间可能存在的关系，再列出三个观察重点。"
)
PREFIX = "先核对一周记录。"


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-resume-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=[
            "--ros-args", "-p", "rag_enabled:=false",
            "-p", "power_l2_enabled:=false", "-p", "stream_enabled:=true",
        ])
        agent = AgentNode()
        observer = Node("ros_partial_resume_smoke")
        seen = {"text": [], "route": [], "sources": [], "done": [], "chunks": []}
        for topic, key, depth in (
            ("/text_response", "text", 10),
            ("/edge_route_decision", "route", 10),
            ("/rag_sources", "sources", 10),
            ("/task_done", "done", 10),
            ("/tts_sentence_input", "chunks", 20),
        ):
            observer.create_subscription(
                String, topic, lambda msg, dest=key: seen[dest].append(msg.data), depth)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        executor = SingleThreadedExecutor()
        executor.add_node(agent)
        executor.add_node(observer)

        original_build_context = agent.cerebellum._build_context
        original_chat = agent.model_client.chat_completion
        local_calls = []

        def high_confidence_context(user_text, fast, qos):
            system, context, sources, _ = original_build_context(user_text, fast, qos)
            return system, context, sources, {
                "confidence": "high", "confidence_score": 0.9,
            }

        def interrupted_cloud_stream(messages, max_tokens=512):
            yield PREFIX
            raise ConnectionError("injected_cloud_stream_interrupt")

        def tracked_local_chat(messages, max_tokens=512):
            local_calls.append(agent.model_client.llm_mode)
            return original_chat(messages, max_tokens=max_tokens)

        agent.cerebellum._build_context = high_confidence_context
        agent.model_client.chat_completion_stream = interrupted_cloud_stream
        agent.model_client.chat_completion = tracked_local_chat
        agent.model_client.online_api_key = "test-only-no-network-call"
        agent.edge.decide = lambda: {
            "network_quality": "excellent", "network_status": "online",
            "streaming_mode": True, "model_tier": "local_small",
            "rag_top_k": 0, "graph_enabled": False,
            "max_history_turns": 0, "max_tokens": 96,
            "resource_level": "normal", "memory_available_mb": 2048,
            "latency_ms": 100,
        }
        agent.network_monitor.get_network_quality = lambda: "excellent"
        try:
            started = time.monotonic()
            while time.monotonic() - started < 1:
                executor.spin_once(timeout_sec=0.1)
            publisher.publish(String(data=QUESTION))
            while not seen["done"] and time.monotonic() - started < 90:
                executor.spin_once(timeout_sec=0.2)
            for _ in range(10):
                executor.spin_once(timeout_sec=0.05)
            route = json.loads(seen["route"][-1]) if seen["route"] else {}
            sources = json.loads(seen["sources"][-1]) if seen["sources"] else {}
            answer = seen["text"][-1] if seen["text"] else ""
            chunks = [chunk for chunk in seen["chunks"] if chunk != "__STREAM_END__"]
            status = agent.state_sync.get_public_status()
            result = {
                "device": "192.168.0.100",
                "test": "injected cloud stream interruption, real Qwen local ROS continuation",
                "cloud_prefix": PREFIX,
                "cloud_condition": "test-injected partial stream and connection error; no cloud API call",
                "local_model": "Qwen3.5-4B-UD-Q4_K_XL via llama-server",
                "route_target": route.get("target"),
                "backend_used": sources.get("execution_target"),
                "handoffs": sources.get("handoffs", []),
                "local_call_modes": local_calls,
                "answer_excerpt": answer[:400],
                "answer_length": len(answer),
                "prefix_occurrences": answer.count(PREFIX),
                "acknowledges_missing_records": any(
                    marker in answer for marker in ("没有", "缺少", "未提供", "无法", "暂无")),
                "speech_chunks": chunks,
                "streaming_used": sources.get("streaming_used"),
                "conversation_turns": status.get("conversation_turns"),
                "wal_replay_error": status.get("wal_replay_error"),
                "task_done": bool(seen["done"]),
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
            }
            output = Path(__file__).with_name("jetson_ros_partial_resume_result.json")
            output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("RESUME_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not (result["task_done"] and result["route_target"] == "cloud"
                    and result["backend_used"] == "local"
                    and result["local_call_modes"] == ["offline"]
                    and result["prefix_occurrences"] == 1
                    and result["answer_length"] > len(PREFIX)
                    and result["acknowledges_missing_records"]
                    and result["conversation_turns"] == 1
                    and result["wal_replay_error"] is None
                    and any("cloud" in handoff and "local" in handoff
                            for handoff in result["handoffs"])):
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(agent)
            observer.destroy_node()
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
