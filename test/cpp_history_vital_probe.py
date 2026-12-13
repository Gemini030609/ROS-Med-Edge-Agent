"""A restored blood-pressure number must not reappear in the next cloud request."""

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
        CLOUD_BODIES.append(raw)
        try:
            messages = json.loads(raw).get("messages", [])
            echoed = next(item.get("content", "") for item in reversed(messages) if item.get("role") == "user")
        except (json.JSONDecodeError, StopIteration, AttributeError):
            echoed = "已收到。"
        if "血压" in echoed:
            content = echoed
        else:
            content = "继续观察。"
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


def message_text(body: str) -> str:
    try:
        messages = json.loads(body).get("messages", [])
    except json.JSONDecodeError:
        return body
    return "\n".join(item.get("content", "") for item in messages if isinstance(item, dict))


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "218"
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_history_vital_probe")
            self.answers = []
            self.asr = self.create_publisher(String, "/asr_result", 10)
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)

    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    home = "/tmp/patent-history-vital-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "218",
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
        node.asr.publish(String(data="请详细解释为什么血压140/90需要复查。"))
        deadline = time.time() + 12
        while time.time() < deadline and not node.answers:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.asr.publish(String(data="请详细解释为什么要继续观察。"))
        deadline = time.time() + 12
        while time.time() < deadline and len(node.answers) < 2:
            rclpy.spin_once(node, timeout_sec=0.1)
        later = message_text(CLOUD_BODIES[-1]) if CLOUD_BODIES else ""
        report = {
            "answers": node.answers,
            "requests": len(CLOUD_BODIES),
            "later": later,
        }
        ok = (
            len(node.answers) >= 2
            and "血压140/90" in node.answers[0]
            and "140" not in later
            and "90" not in later
            and "血压（偏高区间）" in later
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
