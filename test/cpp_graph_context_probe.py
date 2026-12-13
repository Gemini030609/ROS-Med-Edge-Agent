"""A matched question carries knowledge-graph relations into the local brain request."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

BODIES: list[str] = []


class Local(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        BODIES.append(self.rfile.read(length).decode("utf-8", errors="replace"))
        payload = json.dumps(
            {"choices": [{"message": {"content": "已结合图谱说明。"}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


def system_text(body: str) -> str:
    try:
        message = json.loads(body)["messages"][0]
    except (json.JSONDecodeError, KeyError, IndexError):
        return ""
    return message.get("content", "") if isinstance(message, dict) else ""


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "226"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-graph-context-home"
    os.makedirs(home, exist_ok=True)
    local = ThreadingHTTPServer(("127.0.0.1", 0), Local)
    threading.Thread(target=local.serve_forever, daemon=True).start()
    env = os.environ.copy()
    env.update({"ROS_HOME": home, "MED_AGENT_WS": workspace, "ROS_DOMAIN_ID": "226"})
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "power_apply:=false",
         "-p", f"llama_port:={local.server_address[1]}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("graph_context_probe")
    answers = []
    sources = []
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/rag_sources", lambda msg: sources.append(msg.data), 10)
    speech = node.create_publisher(String, "/asr_result", 10)
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        speech.publish(String(data="高血压"))
        deadline = time.time() + 12
        while time.time() < deadline and not answers:
            rclpy.spin_once(node, timeout_sec=0.1)
        speech.publish(String(data="帮我看看"))
        deadline = time.time() + 12
        while time.time() < deadline and len(answers) < 2:
            rclpy.spin_once(node, timeout_sec=0.1)
        systems = [system_text(item) for item in BODIES]
        graph_sources = []
        for raw in sources:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, list):
                graph_sources.append(any(item.get("kind") == "knowledge_graph" for item in parsed if isinstance(item, dict)))
        report = {
            "answers": answers,
            "graph_in_first": any("知识图谱路径" in item and "高血压 -[症状]-> 头痛" in item for item in systems[:1]),
            "graph_in_second": any("知识图谱路径" in item for item in systems[1:2]),
            "graph_source": graph_sources,
            "requests": len(BODIES),
        }
        ok = (
            report["graph_in_first"]
            and report["graph_in_second"] is False
            and report["graph_source"][:1] == [True]
            and answers[:1] == ["已结合图谱说明。"]
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        local.shutdown()
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()


if __name__ == "__main__":
    raise SystemExit(main())
