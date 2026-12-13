"""Encoded image content keeps a complex question on the device."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLOUD_BODIES: list[str] = []


class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        CLOUD_BODIES.append(self.rfile.read(length).decode("utf-8", errors="replace"))
        payload = json.dumps(
            {"choices": [{"message": {"content": "云端不该看到图像。"}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


class Local(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        payload = json.dumps(
            {"choices": [{"message": {"content": "图像留在端侧，只做文字说明。"}}]},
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
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_media_barrier_probe")
            self.answers = []
            self.routes = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/edge_route_decision", lambda msg: self.routes.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

    os.environ["ROS_DOMAIN_ID"] = "192"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    local = ThreadingHTTPServer(("127.0.0.1", 0), Local)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    threading.Thread(target=local.serve_forever, daemon=True).start()
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "192",
        "ROS_HOME": "/tmp/patent-media-barrier-home",
        "MED_AGENT_WS": workspace,
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{cloud.server_address[1]}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "rag_enabled:=false",
         "-p", "power_apply:=false",
         "-p", f"llama_port:={local.server_address[1]}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.asr.publish(String(data="请详细解释为什么需要把睡眠和饮食一起看。附图 image/jpeg;base64,AAAA"))
        deadline = time.time() + 12
        while time.time() < deadline and not (node.answers and node.routes):
            rclpy.spin_once(node, timeout_sec=0.1)
        route = json.loads(node.routes[-1]) if node.routes else {}
        cloud_text = "\n".join(CLOUD_BODIES)
        report = {
            "privacy": route.get("privacy"),
            "target": route.get("target"),
            "reason": route.get("reason"),
            "answer": node.answers[-1] if node.answers else "",
            "cloud_hits": len(CLOUD_BODIES),
            "cloud_has_base64": "AAAA" in cloud_text or "base64" in cloud_text,
        }
        ok = (
            report["privacy"] == "critical"
            and report["target"] == "local"
            and report["cloud_hits"] == 0
            and report["cloud_has_base64"] is False
            and report["answer"] == "图像留在端侧，只做文字说明。"
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        cloud.shutdown()
        local.shutdown()
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()


if __name__ == "__main__":
    raise SystemExit(main())
