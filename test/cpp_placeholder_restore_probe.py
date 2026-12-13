"""Names can be restored on device; phone placeholders cannot."""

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
            parsed = json.loads(raw)
            body = json.dumps(parsed, ensure_ascii=False)
            users = [item.get("content", "") for item in parsed.get("messages", []) if item.get("role") == "user"]
            latest = users[-1] if users else body
        except json.JSONDecodeError:
            body = raw
            latest = raw
        CLOUD_BODIES.append(body)
        if "姓名留在端侧" in latest:
            content = "您好[姓名留在端侧]。"
        else:
            content = "已记录[手机号留在端侧]。"
        payload = json.dumps(
            {"choices": [{"message": {"content": content}}]},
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
    os.environ["ROS_DOMAIN_ID"] = "206"
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_placeholder_restore_probe")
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
    home = "/tmp/patent-placeholder-restore-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "206",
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
         "-p", "lease_ttl_sec:=12.0"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.ask("请详细解释为什么需要把睡眠和饮食一起看。我叫张三")
        node.ask("请详细解释为什么需要把睡眠和饮食一起看。手机13812345678")
        report = {
            "answers": node.answers,
            "name_in_cloud": ["张三" in body for body in CLOUD_BODIES],
            "phone_in_cloud": ["13812345678" in body for body in CLOUD_BODIES],
        }
        ok = (
            len(node.answers) >= 2
            and node.answers[0] == "您好张三。"
            and node.answers[1] == "已记录[手机号留在端侧]。"
            and report["name_in_cloud"] == [False, False]
            and report["phone_in_cloud"] == [False, False]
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
