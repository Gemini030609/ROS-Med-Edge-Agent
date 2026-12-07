"""Exercise ROS deep-idle wake and local readiness without stopping a real server."""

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
from utils.power_policy import PowerMode


class FakeLlama:
    def __init__(self):
        self.events = []

    def stop(self):
        self.events.append("stop")
        return True

    def start_async(self):
        self.events.append("start")
        return True

    def wait_until_ready(self, timeout_sec=40):
        self.events.append("ready")
        return True

    def is_running(self):
        return "ready" in self.events


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-power-wake-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=["--ros-args", "-p", "rag_enabled:=false",
                         "-p", "power_l2_enabled:=true",
                         "-p", "power_deep_idle_sec:=1.0"])
        agent = AgentNode()
        observer = Node("power_wake_observer")
        fake = FakeLlama()
        agent.power.llama = fake
        seen = {"text": [], "done": []}
        observer.create_subscription(
            String, "/text_response", lambda m: seen["text"].append(m.data), 10)
        observer.create_subscription(
            String, "/task_done", lambda m: seen["done"].append(m.data), 10)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        agent.edge.decide = lambda: {
            "network_quality": "excellent", "network_status": "online",
            "streaming_mode": False, "model_tier": "local_small",
            "rag_top_k": 0, "graph_enabled": False, "max_history_turns": 0,
            "max_tokens": 32, "resource_level": "normal", "memory_available_mb": 2048,
            "latency_ms": 100,
        }
        agent.router.route = lambda **kwargs: RouteDecision(
            target="local", reason="wake test", complexity="simple",
            complexity_score=0.2, privacy_level="low",
            network_quality="excellent", require_sanitize=False,
            allow_cloud=False, force_local=True)
        model_events = []

        def reason(messages, *, backend, **kwargs):
            model_events.append((backend, tuple(fake.events)))
            return CerebrumResult(text="已恢复本地回答。", backend=backend)

        agent.cerebrum.reason = reason
        executor = SingleThreadedExecutor()
        executor.add_node(agent)
        executor.add_node(observer)
        try:
            agent.power._last_activity = time.time() - 2
            agent._power_tick()
            entered = agent.power.mode == PowerMode.DEEP_IDLE
            for _ in range(5):
                executor.spin_once(timeout_sec=0.1)
            publisher.publish(String(data="请总结最近一周健康记录，并解释作息和步行的关系。"))
            deadline = time.monotonic() + 15
            while not seen["done"] and time.monotonic() < deadline:
                executor.spin_once(timeout_sec=0.1)
            result = {
                "device": "192.168.0.100",
                "test": "ROS deep-idle wake with fake llama process manager",
                "entered_deep_idle": entered,
                "final_mode": agent.power.mode,
                "manager_events": fake.events,
                "model_calls": model_events,
                "reply_received": bool(seen["text"]),
                "task_done": bool(seen["done"]),
                "real_server_stopped": False,
            }
            result["passed"] = (
                entered and result["final_mode"] == PowerMode.ACTIVE
                and fake.events == ["stop", "start", "ready"]
                and len(model_events) == 1 and model_events[0][0] == "local"
                and model_events[0][1] == ("stop", "start", "ready")
                and result["reply_received"] and result["task_done"]
            )
            Path(__file__).with_name("jetson_power_wake_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("POWER_WAKE_RESULT=" + json.dumps(result, ensure_ascii=True))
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
