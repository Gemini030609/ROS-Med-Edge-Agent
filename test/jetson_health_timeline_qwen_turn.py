"""Run one real Qwen ROS turn with a recent multimodal timeline packet."""

from __future__ import annotations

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
from med_agent.health_runtime_node import HealthRuntimeNode
from utils.power_policy import LlamaServerManager


ROOT = Path(__file__).resolve().parents[1]
PORT = 19104
QUESTION = "请根据最近的健康事件，简要概括语音、体征和图像三项观察信息，不要作诊断。"


def main():
    os.environ["MED_AGENT_WS"] = str(ROOT)
    os.environ["MED_AGENT_OFFLINE_HOST"] = f"http://127.0.0.1:{PORT}"
    manager = LlamaServerManager(port=PORT, workspace_root=str(ROOT))
    if manager.is_running() or manager._pid_hint():
        raise SystemExit(f"isolated port {PORT} is occupied")
    result = {
        "device": "192.168.0.100", "test": "real Qwen ROS turn with timeline context",
        "question": QUESTION, "port": PORT,
        "scope": "Synthetic timeline inputs and one real local Qwen generation; no physical sensors or clinical accuracy test",
    }
    launched = False
    with tempfile.TemporaryDirectory(prefix="med-agent-timeline-qwen-") as temp:
        os.environ["ROS_HOME"] = temp
        runtime = agent = observer = executor = None
        try:
            launched = manager.start_async()
            result["model_ready"] = launched and manager.wait_until_ready(timeout_sec=75)
            if not result["model_ready"]:
                raise RuntimeError("local Qwen service did not become ready")
            rclpy.init(args=[
                "--ros-args", "-p", "rag_enabled:=false",
                "-p", "long_memory_enabled:=false",
                "-p", "power_l2_enabled:=false",
                "-p", "stream_enabled:=false",
                "-p", "cascade_enabled:=false",
            ])
            runtime = HealthRuntimeNode()
            agent = AgentNode()
            agent.edge.decide = lambda: {
                "network_quality": "offline", "network_status": "offline",
                "streaming_mode": False, "model_tier": "local_small",
                "rag_top_k": 0, "graph_enabled": False, "max_history_turns": 0,
                "max_tokens": 128, "resource_level": "normal", "memory_available_mb": 2048,
                "latency_ms": 100,
            }
            captured = {}
            original_build_context = agent.cerebellum._build_context

            def capture_context(user_text, fast, qos):
                output = original_build_context(user_text, fast, qos)
                captured["timeline"] = "[近期多模态健康事件]" in output[0]
                captured["vital"] = '"systolic": 150' in output[0]
                captured["image"] = "面色变化" in output[0]
                return output

            agent.cerebellum._build_context = capture_context
            observer = Node("timeline_qwen_turn_observer")
            seen = {"answer": [], "done": [], "route": [], "sources": []}
            for topic, key in (
                ("/text_response", "answer"), ("/task_done", "done"),
                ("/edge_route_decision", "route"), ("/rag_sources", "sources"),
            ):
                observer.create_subscription(
                    String, topic, lambda msg, dest=key: seen[dest].append(msg.data), 10)
            event_pub = observer.create_publisher(String, "/health_event_input", 10)
            asr_pub = observer.create_publisher(String, "/asr_result", 10)
            executor = SingleThreadedExecutor()
            for node in (runtime, agent, observer):
                executor.add_node(node)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                executor.spin_once(timeout_sec=0.1)
            base = time.time()
            for event in (
                {"event_id": "voice", "modality": "voice", "device_id": "asr",
                 "local_ts": base, "timestamp_unit": "s", "payload": {"text": "头晕"}},
                {"event_id": "vital", "modality": "vital", "device_id": "cuff",
                 "local_ts": base + 0.1, "timestamp_unit": "s",
                 "payload": {"systolic": 150, "diastolic": 95}},
                {"event_id": "image", "modality": "image", "device_id": "camera",
                 "local_ts": base + 0.2, "timestamp_unit": "s",
                 "payload": {"description": "面色变化"}},
            ):
                event_pub.publish(String(data=json.dumps(event, ensure_ascii=False)))
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                executor.spin_once(timeout_sec=0.1)
                if (agent.cerebellum._health_packet_json and
                        len(json.loads(agent.cerebellum._health_packet_json)["modalities"]) == 3):
                    break
            result["packet_ready"] = bool(agent.cerebellum._health_packet_json)
            if not result["packet_ready"]:
                raise RuntimeError("AgentNode did not receive timeline packet")
            start = time.monotonic()
            asr_pub.publish(String(data=QUESTION))
            deadline = time.monotonic() + 90
            while not seen["done"] and time.monotonic() < deadline:
                executor.spin_once(timeout_sec=0.2)
            for _ in range(6):
                executor.spin_once(timeout_sec=0.05)
            result.update({
                "elapsed_ms": round((time.monotonic() - start) * 1000, 2),
                "task_done": bool(seen["done"]),
                "answer_present": bool(seen["answer"] and seen["answer"][-1].strip()),
                "answer_excerpt": seen["answer"][-1][:160] if seen["answer"] else "",
                "route_target": json.loads(seen["route"][-1]).get("target") if seen["route"] else None,
                "context_seen_by_model_turn": captured,
            })
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if agent and getattr(agent, "_stream_thread", None) and agent._stream_thread.is_alive():
                agent._stream_cancelled.set()
                agent._stream_thread.join(timeout=5)
            if executor:
                for node in (observer, agent, runtime):
                    if node:
                        executor.remove_node(node)
            for node in (observer, agent, runtime):
                if node:
                    node.destroy_node()
            if rclpy.ok():
                rclpy.try_shutdown()
            result["test_server_stopped"] = manager.stop() if launched else True
            result["test_port_closed"] = not manager.is_running()
    result["passed"] = bool(
        result.get("model_ready") and result.get("packet_ready")
        and result.get("task_done") and result.get("answer_present")
        and result.get("route_target") == "local"
        and all(result.get("context_seen_by_model_turn", {}).values())
        and len(result.get("context_seen_by_model_turn", {})) == 3
        and result.get("test_port_closed")
    )
    print("QWEN_TIMELINE_RESULT=" + json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
