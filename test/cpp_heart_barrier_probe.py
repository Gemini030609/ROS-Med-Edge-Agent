"""Exact heart-rate numbers become bands before a cloud request."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLOUD_BODIES: list[str] = []
TEXT = "请详细解释为什么心率110和心率55需要分开看。"


class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            CLOUD_BODIES.append(json.dumps(json.loads(raw), ensure_ascii=False))
        except json.JSONDecodeError:
            CLOUD_BODIES.append(raw)
        payload = json.dumps(
            {"choices": [{"message": {"content": "已按心率区间说明。"}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "214"
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_heart_barrier_probe")
            self.answers = []
            self.routes = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/edge_route_decision", lambda msg: self.routes.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    home = "/tmp/patent-heart-barrier-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "214",
        "ROS_HOME": home,
        "MED_AGENT_WS": workspace,
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{cloud.server_address[1]}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false", "-p", "lease_ttl_sec:=12.0"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.asr.publish(String(data=TEXT))
        deadline = time.time() + 12
        while time.time() < deadline and not (node.answers and node.routes and CLOUD_BODIES):
            rclpy.spin_once(node, timeout_sec=0.1)
        route = json.loads(node.routes[-1]) if node.routes else {}
        body = CLOUD_BODIES[-1] if CLOUD_BODIES else ""
        user_text = ""
        try:
            messages = json.loads(body).get("messages", [])
            user_text = next(item.get("content", "") for item in reversed(messages) if item.get("role") == "user")
        except (json.JSONDecodeError, StopIteration, AttributeError):
            user_text = body
        report = {
            "privacy": route.get("privacy"),
            "target": route.get("target"),
            "high_number": "110" in user_text,
            "low_number": "55" in user_text,
            "high_band": "心率（偏高区间）" in user_text,
            "low_band": "心率（偏低区间）" in user_text,
            "answer": node.answers[-1] if node.answers else "",
        }
        ok = (
            report["target"] == "cloud"
            and report["privacy"] == "medium"
            and report["high_number"] is False
            and report["low_number"] is False
            and report["high_band"] is True
            and report["low_band"] is True
            and report["answer"] == "已按心率区间说明。"
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        cloud.shutdown()
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()


if __name__ == "__main__":
    raise SystemExit(main())
