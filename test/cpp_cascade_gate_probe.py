"""Local answers with an evidence gap escalate; supported answers stay on device."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

CLOUD_HITS = {"n": 0}


class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        CLOUD_HITS["n"] += 1
        payload = json.dumps(
            {"choices": [{"message": {"content": "云端已复核该剂量。"}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


class Probe(Node):
    def __init__(self) -> None:
        super().__init__("cpp_cascade_gate_probe")
        self.answers = []
        self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def ask(self, text: str) -> str:
        before = len(self.answers)
        self.asr.publish(String(data=text))
        deadline = time.time() + 12
        while time.time() < deadline and len(self.answers) == before:
            rclpy.spin_once(self, timeout_sec=0.1)
        return self.answers[-1] if len(self.answers) > before else ""


def run_case(workspace: str, cloud_url: str, answer: str, home: str) -> str:
    root = Path(home) / "ws"
    kb = root / "src" / "med_agent" / "knowledge_base"
    kb.mkdir(parents=True, exist_ok=True)
    (kb / "note.md").write_text("帮我看看。证据：布洛芬 400mg。\n", encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "183",
        "ROS_HOME": home,
        "MED_AGENT_WS": str(root),
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": cloud_url,
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "power_apply:=false",
         "-p", "rag_enabled:=true",
         "-p", "debug_local_answer:=" + answer],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not rclpy.ok():
        rclpy.init(args=None)
    node = Probe()
    try:
        node.spin_for = None
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        return node.ask("帮我看看")
    finally:
        node.destroy_node()
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "183"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    cloud_url = f"http://127.0.0.1:{cloud.server_address[1]}/v1/chat/completions"
    rclpy.init(args=None)
    try:
        before = CLOUD_HITS["n"]
        escalated = run_case(workspace, cloud_url, "请服用布洛芬 600mg。", "/tmp/patent-cascade-gap-home")
        gap_hits = CLOUD_HITS["n"] - before
        before = CLOUD_HITS["n"]
        accepted = run_case(workspace, cloud_url, "建议休息并复测。", "/tmp/patent-cascade-accept-home")
        accept_hits = CLOUD_HITS["n"] - before
        report = {
            "escalated": escalated,
            "gap_hits": gap_hits,
            "accepted": accepted,
            "accept_hits": accept_hits,
        }
        ok = escalated == "云端已复核该剂量。" and gap_hits == 1 and accepted == "建议休息并复测。" and accept_hits == 0
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        cloud.shutdown()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
