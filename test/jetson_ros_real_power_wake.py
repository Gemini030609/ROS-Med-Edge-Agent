"""Run one ROS slow turn after a real isolated Qwen deep-idle cycle."""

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
from utils.dynamic_router import RouteDecision
from utils.power_policy import LlamaServerManager, PowerMode


ROOT = Path(__file__).resolve().parents[1]
PORT = 19102
QUESTION = "请用一句话说明睡眠不足可能怎样影响白天的注意力。"


def main():
    result_tag = os.environ.get("POWER_RESULT_TAG", "")
    result_suffix = f"_{result_tag}" if result_tag else ""
    os.environ["MED_AGENT_WS"] = str(ROOT)
    os.environ["MED_AGENT_OFFLINE_HOST"] = f"http://127.0.0.1:{PORT}"
    os.environ["MED_AGENT_CPU_AFFINITY"] = "0"
    os.environ.pop("LLAMA_MODEL", None)
    os.environ.pop("N_GPU_LAYERS", None)
    os.environ.pop("CTX_SIZE", None)
    with tempfile.TemporaryDirectory(prefix="med-agent-ros-power-real-") as temp:
        os.environ["ROS_HOME"] = temp
        manager = LlamaServerManager(port=PORT, workspace_root=str(ROOT))
        if manager.is_running() or manager._pid_hint():
            raise SystemExit(f"isolated port {PORT} is already occupied")
        initial_launched = False
        agent = None
        observer = None
        executor = None
        result = {
            "device": "192.168.0.100",
            "test": "ROS AgentNode real Qwen deep-idle stop, cold wake and local slow turn",
            "model_profile": os.environ.get("MED_AGENT_PROFILE", "voice"),
            "port": PORT,
            "question": QUESTION,
            "scope": "Isolated model process and synthetic ROS text input; no physical microphone or wattmeter",
        }
        try:
            initial_launched = manager.start_async()
            result["initial_ready"] = initial_launched and manager.wait_until_ready(timeout_sec=75)
            if not result["initial_ready"]:
                raise RuntimeError("initial model did not become ready")
            rclpy.init(args=[
                "--ros-args", "-p", "rag_enabled:=false",
                "-p", "long_memory_enabled:=false",
                "-p", "power_l2_enabled:=true",
                "-p", "power_deep_idle_sec:=1.0",
                "-p", f"llama_port:={PORT}",
            ])
            agent = AgentNode()
            observer = Node("ros_real_power_wake_observer")
            seen = {"answer": [], "done": [], "route": [], "sources": []}
            for topic, key in (
                ("/text_response", "answer"),
                ("/task_done", "done"),
                ("/edge_route_decision", "route"),
                ("/rag_sources", "sources"),
            ):
                observer.create_subscription(
                    String, topic, lambda msg, dest=key: seen[dest].append(msg.data), 10)
            publisher = observer.create_publisher(String, "/asr_result", 10)
            agent.router.route = lambda **kwargs: RouteDecision(
                target="local", reason="isolated wake test", complexity="simple",
                complexity_score=0.2, privacy_level="low",
                network_quality="excellent", require_sanitize=False,
                allow_cloud=False, force_local=True)
            agent.edge.decide = lambda: {
                "network_quality": "excellent", "network_status": "online",
                "streaming_mode": False, "model_tier": "local_small",
                "rag_top_k": 0, "graph_enabled": False, "max_history_turns": 0,
                "max_tokens": 80, "resource_level": "normal", "memory_available_mb": 2048,
                "latency_ms": 100,
            }
            waits = []
            real_wait = agent.power.llama.wait_until_ready

            def measured_wait(timeout_sec=40):
                start = time.monotonic()
                ready = real_wait(timeout_sec=timeout_sec)
                waits.append({"ready": ready,
                              "elapsed_ms": round((time.monotonic() - start) * 1000, 2)})
                return ready

            agent.power.llama.wait_until_ready = measured_wait
            executor = SingleThreadedExecutor()
            executor.add_node(agent)
            executor.add_node(observer)
            agent.power._last_activity = time.time() - 2
            agent._power_tick()
            result["idle_mode"] = agent.power.mode
            result["stopped_after_idle"] = not manager.is_running()
            for _ in range(6):
                executor.spin_once(timeout_sec=0.1)
            start = time.monotonic()
            publisher.publish(String(data=QUESTION))
            deadline = time.monotonic() + 90
            while not seen["done"] and time.monotonic() < deadline:
                executor.spin_once(timeout_sec=0.2)
            for _ in range(8):
                executor.spin_once(timeout_sec=0.05)
            result["elapsed_ms"] = round((time.monotonic() - start) * 1000, 2)
            result["wake_waits"] = waits
            result["final_power_mode"] = agent.power.mode
            result["answer_excerpt"] = seen["answer"][-1][:160] if seen["answer"] else ""
            result["answer_present"] = bool(result["answer_excerpt"].strip())
            result["task_done"] = bool(seen["done"])
            result["backend_used"] = (
                json.loads(seen["sources"][-1]).get("execution_target")
                if seen["sources"] else None)
            result["conversation_turns"] = agent.state_sync.get_public_status().get("conversation_turns")
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if executor is not None:
                if observer is not None:
                    executor.remove_node(observer)
                if agent is not None:
                    executor.remove_node(agent)
            if observer is not None:
                observer.destroy_node()
            if agent is not None:
                agent.destroy_node()
            if rclpy.ok():
                rclpy.try_shutdown()
            result["test_server_stopped_after_run"] = manager.stop() if initial_launched else True
            result["test_port_closed_after_run"] = not manager.is_running()
        result["passed"] = bool(
            result.get("initial_ready")
            and result.get("idle_mode") == PowerMode.DEEP_IDLE
            and result.get("stopped_after_idle")
            and len(result.get("wake_waits", [])) == 1
            and result["wake_waits"][0]["ready"]
            and result.get("final_power_mode") == PowerMode.ACTIVE
            and result.get("backend_used") == "local"
            and result.get("answer_present")
            and result.get("task_done")
            and result.get("conversation_turns") == 1
            and result.get("test_port_closed_after_run")
        )
        Path(__file__).with_name(
            f"jetson_ros_real_power_wake{result_suffix}_result.json"
        ).write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("ROS_REAL_POWER_RESULT=" + json.dumps(result, ensure_ascii=True))
        if not result["passed"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
