"""Cloud history keeps only the configured number of recent turns."""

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
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            CLOUD_BODIES.append(json.dumps(json.loads(raw), ensure_ascii=False))
        except json.JSONDecodeError:
            CLOUD_BODIES.append(raw)
        payload = json.dumps(
            {"choices": [{"message": {"content": "云端简短回答。"}}]},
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
    os.environ["ROS_DOMAIN_ID"] = "211"
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_history_limit_probe")
            self.answers = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

        def ask(self, text: str) -> None:
            before = len(self.answers)
            self.asr.publish(String(data=text))
            deadline = time.time() + 12
            while time.time() < deadline and len(self.answers) == before:
                rclpy.spin_once(self, timeout_sec=0.1)

    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    home = "/tmp/patent-history-limit-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "211",
        "ROS_HOME": home,
        "MED_AGENT_WS": workspace,
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{cloud.server_address[1]}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "rag_enabled:=false",
         "-p", "power_apply:=false",
         "-p", "max_history_turns:=1",
         "-p", "lease_ttl_sec:=12.0"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    prefix = "请详细解释为什么需要把睡眠和饮食一起看。"
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.ask(prefix + "第一轮ALPHA")
        node.ask(prefix + "第二轮BETA")
        node.ask(prefix + "第三轮GAMMA")
        third = json.loads(CLOUD_BODIES[-1]) if CLOUD_BODIES else {}
        messages = third.get("messages", [])
        roles = [item.get("role") for item in messages]
        blob = json.dumps(third, ensure_ascii=False)
        report = {
            "message_count": len(messages),
            "roles": roles,
            "has_alpha": "ALPHA" in blob,
            "has_beta": "BETA" in blob,
            "has_gamma": "GAMMA" in blob,
            "answers": len(node.answers),
        }
        ok = (
            report["answers"] == 3
            and report["message_count"] == 4
            and report["roles"] == ["system", "user", "assistant", "user"]
            and report["has_alpha"] is False
            and report["has_beta"] is True
            and report["has_gamma"] is True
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
