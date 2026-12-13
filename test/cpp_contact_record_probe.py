"""Email and chart numbers stay on device; a spoken name can be restored."""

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
            body = json.loads(raw)
            CLOUD_BODIES.append(json.dumps(body, ensure_ascii=False))
            messages = body.get("messages", [])
            echoed = next(item.get("content", "") for item in reversed(messages) if item.get("role") == "user")
        except (json.JSONDecodeError, StopIteration, AttributeError):
            CLOUD_BODIES.append(raw)
            echoed = raw
        payload = json.dumps(
            {"choices": [{"message": {"content": echoed}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


def user_text(body: str) -> str:
    try:
        messages = json.loads(body).get("messages", [])
        return next(item.get("content", "") for item in reversed(messages) if item.get("role") == "user")
    except (json.JSONDecodeError, StopIteration, AttributeError):
        return body


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "199"
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_contact_record_probe")
            self.answers = []
            self.routes = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/edge_route_decision", lambda msg: self.routes.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

        def ask(self, text: str) -> tuple[str, str, dict]:
            before_answers = len(self.answers)
            before_routes = len(self.routes)
            before_cloud = len(CLOUD_BODIES)
            self.asr.publish(String(data=text))
            deadline = time.time() + 12
            while time.time() < deadline and not (
                len(self.answers) > before_answers
                and len(self.routes) > before_routes
                and len(CLOUD_BODIES) > before_cloud
            ):
                rclpy.spin_once(self, timeout_sec=0.1)
            sent = user_text(CLOUD_BODIES[-1]) if len(CLOUD_BODIES) > before_cloud else ""
            answer = self.answers[-1] if len(self.answers) > before_answers else ""
            route = json.loads(self.routes[-1]) if len(self.routes) > before_routes else {}
            return sent, answer, route

    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    home = "/tmp/patent-contact-record-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "199",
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
        email_sent, email_answer, email_route = node.ask("请详细解释为什么邮箱liudo@example.com没有回音。")
        chart_sent, chart_answer, chart_route = node.ask("请详细解释为什么住院号20240018需要保密。")
        name_sent, name_answer, name_route = node.ask("我是张三，请详细解释为什么需要复查。")
        plain_sent, plain_answer, plain_route = node.ask("请详细解释为什么我是不是该复查。")
        report = {
            "email": {
                "privacy": email_route.get("privacy"),
                "target": email_route.get("target"),
                "sent": email_sent,
                "answer": email_answer,
            },
            "chart": {
                "privacy": chart_route.get("privacy"),
                "target": chart_route.get("target"),
                "sent": chart_sent,
                "answer": chart_answer,
            },
            "name": {
                "privacy": name_route.get("privacy"),
                "target": name_route.get("target"),
                "sent": name_sent,
                "answer": name_answer,
            },
            "plain": {
                "sent": plain_sent,
                "answer": plain_answer,
            },
        }
        ok = (
            email_route.get("target") == "cloud"
            and email_route.get("privacy") == "high"
            and "liudo@example.com" not in email_sent
            and "[邮箱留在端侧]" in email_sent
            and "liudo@example.com" not in email_answer
            and chart_route.get("target") == "cloud"
            and chart_route.get("privacy") == "high"
            and "20240018" not in chart_sent
            and "[住院号留在端侧]" in chart_sent
            and "20240018" not in chart_answer
            and name_route.get("target") == "cloud"
            and name_sent == "我是[姓名留在端侧]，请详细解释为什么需要复查。"
            and name_answer == "我是张三，请详细解释为什么需要复查。"
            and plain_sent == "请详细解释为什么我是不是该复查。"
            and plain_answer == "请详细解释为什么我是不是该复查。"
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
