"""Run the ROS cascade candidate with real local Qwen and bundled RAG+KG."""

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
from utils.cerebrum import CerebrumResult
from utils.dynamic_router import RouteDecision


QUESTION = "高血压患者通常有哪些症状？"


def main():
    live_cloud = "--live-cloud" in sys.argv[1:]
    if live_cloud:
        key = sys.stdin.readline().strip()
        if not key:
            raise SystemExit("missing API key")
        os.environ["DEEPSEEK_API_KEY"] = key
    with tempfile.TemporaryDirectory(prefix="med-agent-cascade-qwen-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=["--ros-args", "-p", "rag_enabled:=true",
                         "-p", "long_memory_enabled:=false", "-p", "power_l2_enabled:=false",
                         "-p", "cascade_enabled:=true", "-p", "stream_enabled:=true"])
        agent = AgentNode()
        observer = Node("cascade_qwen_observer")
        seen = {"text": [], "route": [], "sources": [], "done": [], "speech": []}
        observer.create_subscription(String, "/text_response", lambda m: seen["text"].append(m.data), 10)
        observer.create_subscription(String, "/edge_route_decision", lambda m: seen["route"].append(m.data), 10)
        observer.create_subscription(String, "/rag_sources", lambda m: seen["sources"].append(m.data), 10)
        observer.create_subscription(String, "/task_done", lambda m: seen["done"].append(m.data), 10)
        observer.create_subscription(String, "/tts_sentence_input", lambda m: seen["speech"].append(m.data), 20)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        agent.edge.decide = lambda: {
            "network_quality": "excellent", "streaming_mode": True,
            "max_tokens": 192, "latency_ms": 100, "rag_top_k": 2,
            "graph_enabled": True, "max_history_turns": 0,
            "model_tier": "local_small", "resource_level": "normal",
        }
        agent.router.route = lambda **kwargs: RouteDecision(
            target="local", reason="cascade experiment", complexity="simple",
            complexity_score=0.1, privacy_level="low", network_quality="excellent",
            require_sanitize=False, allow_cloud=True, force_local=False,
        )
        real_reason = agent.cerebrum.reason
        real_verify = agent.cerebellum.cascade_verifier.verify
        calls = []
        local_answer = {"text": ""}
        verification = {"value": None}

        def verify(answer):
            result = real_verify(answer)
            verification["value"] = result.to_dict()
            return result

        def reason(messages, *, backend, **kwargs):
            calls.append(backend)
            if backend == "local":
                result = real_reason(messages, backend=backend, **kwargs)
                local_answer["text"] = result.text
                return result
            if live_cloud:
                return real_reason(messages, backend=backend, **kwargs)
            return CerebrumResult(text="请依据症状和测量记录咨询医生。", backend="cloud")

        agent.cerebrum.reason = reason
        agent.cerebellum.cascade_verifier.verify = verify
        executor = SingleThreadedExecutor()
        executor.add_node(agent)
        executor.add_node(observer)
        try:
            started = time.monotonic()
            for _ in range(10):
                executor.spin_once(timeout_sec=0.1)
            publisher.publish(String(data=QUESTION))
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline and not seen["done"]:
                executor.spin_once(timeout_sec=0.2)
            for _ in range(8):
                executor.spin_once(timeout_sec=0.05)
            route = json.loads(seen["route"][-1]) if seen["route"] else {}
            sources = json.loads(seen["sources"][-1]) if seen["sources"] else {}
            result = {
                "device": "192.168.0.100",
                "test": "ROS cascade with real Qwen local answer and " +
                        ("live DeepSeek cloud answer" if live_cloud else "injected cloud generator"),
                "question": QUESTION,
                "generator_calls": calls,
                "local_answer_excerpt": local_answer["text"][:500],
                "local_answer_present": bool(local_answer["text"]),
                "verification": verification["value"],
                "route_target": route.get("target"),
                "backend_used": sources.get("execution_target"),
                "source_count": len(sources.get("sources") or []),
                "graph_match_count": len(agent.knowledge_base._last_graph_results),
                "task_done": bool(seen["done"]),
                "final_text_present": bool(seen["text"]),
                "final_answer_excerpt": seen["text"][-1][:500] if seen["text"] else "",
                "speech_chunks": len([s for s in seen["speech"] if s != "__STREAM_END__"]),
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                "scope": "Real local Qwen and RAG+KG; " +
                         ("live DeepSeek via temporary host relay" if live_cloud else "cloud answer injected") +
                         "; network QoS overridden",
                "api_key_recorded": False,
            }
            name = "jetson_cascade_qwen_deepseek_result.json" if live_cloud else "jetson_cascade_qwen_result.json"
            Path(__file__).with_name(name).write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print("CASCADE_QWEN_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not (result["local_answer_present"] and result["task_done"]
                    and result["final_text_present"] and result["source_count"] > 0
                    and result["graph_match_count"] > 0 and result["speech_chunks"] > 0
                    and (not live_cloud or (result["backend_used"] == "cloud"
                                            and calls == ["local", "cloud"]))):
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(agent)
            observer.destroy_node()
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
