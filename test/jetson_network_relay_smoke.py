"""Verify real Agent routing through the temporary DeepSeek SSH relay."""

import json
import os
from pathlib import Path
import tempfile
import time

import rclpy

from med_agent.agent_node import AgentNode


QUESTION = (
    "请对照说明连续一周作息、步行和压力管理的变化趋势，"
    "并解释这些因素之间可能存在的关系，再列出三个观察重点。"
)


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-network-relay-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=[
            "--ros-args", "-p", "rag_enabled:=false",
            "-p", "long_memory_enabled:=false",
            "-p", "power_l2_enabled:=false",
        ])
        agent = AgentNode()
        try:
            started = time.perf_counter()
            agent.network_monitor._probe()
            qos = agent.edge.decide()
            route = agent.cerebellum.decide_route(
                QUESTION, "general_chat", [], "", qos)
            result = {
                "device": "192.168.0.100",
                "test": "real provider reachability through temporary SSH relay",
                "probe_url": agent.network_monitor.probe_url,
                "network_quality": qos["network_quality"],
                "probe_latency_ms": qos["latency_ms"],
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                "cloud_eligible": qos["cloud_eligible"],
                "route_target": route.target,
                "route_complexity": route.complexity_score,
                "scope": "Unauthenticated HEAD probe via relay; no DeepSeek generation or API key",
            }
            result["passed"] = (
                result["cloud_eligible"]
                and result["route_target"] == "cloud"
            )
            Path(__file__).with_name("jetson_network_relay_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print("NETWORK_RELAY_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not result["passed"]:
                raise SystemExit(1)
        finally:
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
