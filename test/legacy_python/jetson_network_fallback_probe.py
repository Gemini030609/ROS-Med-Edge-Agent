"""Check the deployed Agent's first-turn and measured offline cloud routing."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import tempfile
import threading
import time

import rclpy

from med_agent.agent_node import AgentNode


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-network-probe-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=[
            "--ros-args", "-p", "rag_enabled:=false",
            "-p", "long_memory_enabled:=false",
            "-p", "power_l2_enabled:=false",
        ])
        agent = AgentNode()
        try:
            configured_probe_url = agent.network_monitor.probe_url
            initial_quality = agent.network_monitor.get_network_quality()
            started = time.perf_counter()
            agent.network_monitor._probe()
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            qos = agent.edge.decide()
            route = agent.cerebellum.decide_route(
                "请比较长期运动、睡眠和压力变化之间的关系，并分步骤说明可能原因。",
                "general_chat", [], "", qos,
            )

            class CloudReachable(BaseHTTPRequestHandler):
                def do_HEAD(self):
                    self.send_response(404)
                    self.end_headers()

                def log_message(self, *_args):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), CloudReachable)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                agent.network_monitor.set_probe_url(
                    f"http://127.0.0.1:{server.server_port}/v1")
                agent.network_monitor._probe()
                online_qos = agent.edge.decide()
                online_route = agent.cerebellum.decide_route(
                    "请对照说明连续一周作息、步行和压力管理的变化趋势，"
                    "并解释这些因素之间可能存在的关系，再列出三个观察重点。",
                    "general_chat", [], "", online_qos,
                )
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
            result = {
                "device": "192.168.0.100",
                "test": "configured cloud endpoint probe and offline local routing",
                "probe_url": configured_probe_url,
                "initial_network_quality": initial_quality,
                "measured_network_quality": qos["network_quality"],
                "probe_elapsed_ms": elapsed_ms,
                "cloud_eligible": qos["cloud_eligible"],
                "force_local_runtime": qos["force_local_runtime"],
                "route_target": route.target,
                "route_force_local": route.force_local,
                "loopback_cloud_eligible": online_qos["cloud_eligible"],
                "loopback_route_target": online_route.target,
                "scope": "Unauthenticated HEAD reachability and local route decisions; no paid API call",
            }
            result["passed"] = all((
                result["initial_network_quality"] == "offline",
                result["measured_network_quality"] == "offline",
                not result["cloud_eligible"],
                result["force_local_runtime"],
                result["route_target"] == "local",
                result["route_force_local"],
                result["loopback_cloud_eligible"],
                result["loopback_route_target"] == "cloud",
            ))
            Path(__file__).with_name("jetson_network_fallback_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(json.dumps(result, ensure_ascii=True))
            if not result["passed"]:
                raise SystemExit(1)
        finally:
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
