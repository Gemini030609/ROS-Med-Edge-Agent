"""Check limited handoff history and non-directive medication wording."""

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

MESSAGE_COUNTS: list[int] = []


class Stub(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        MESSAGE_COUNTS.append(len(body.get("messages", [])))
        payload = json.dumps(
            {"choices": [{"message": {"content": "先从睡眠和饮食一起观察。"}}]},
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
        super().__init__("cpp_claim_gap_probe")
        self.answers = []
        self.routes = []
        self.verdicts = []
        self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
        self.create_subscription(
            String, "/edge_route_decision",
            lambda msg: self.routes.append(json.loads(msg.data)), 10)
        self.create_subscription(
            String, "/cascade_verify_result",
            lambda msg: self.verdicts.append(json.loads(msg.data)), 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)
        self.verify = self.create_publisher(String, "/cascade_verify_request", 10)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "159"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = os.environ.copy()
    env.update({
        "ROS_HOME": "/tmp/patent-history-home",
        "MED_AGENT_WS": workspace,
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{port}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    lib = workspace + "/install/med_agent_cpp/lib/med_agent_cpp"
    agent = subprocess.Popen(
        [lib + "/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false", "-p", "max_history_turns:=2"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    health = subprocess.Popen(
        [lib + "/health_runtime_cpp_node", "--ros-args",
         "-p", "rules_path:=" + workspace + "/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=" + env["ROS_HOME"] + "/audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        node.spin_for(2.0)
        first = "请详细解释为什么运动和睡眠要放在一起看。"
        second = "请详细解释为什么饮食也要一起看。如果一方面吃得少，另一方面睡得少，先看哪一项。"
        node.asr.publish(String(data=first))
        deadline = time.time() + 20
        while time.time() < deadline and len(node.answers) < 1:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.asr.publish(String(data=second))
        deadline = time.time() + 8
        while time.time() < deadline and len(MESSAGE_COUNTS) < 2 and len(node.routes) < 2:
            rclpy.spin_once(node, timeout_sec=0.1)
        if len(MESSAGE_COUNTS) < 2 and len(node.routes) < 2:
            node.asr.publish(String(data=second))
        deadline = time.time() + 25
        while time.time() < deadline and len(node.answers) < 2:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.verify.publish(String(data=json.dumps({
            "probe_id": "negated",
            "text": "不建议停药，按原方案继续。",
            "confidence": 0.95,
            "evidence": ["不建议停药，按原方案继续。"],
        }, ensure_ascii=False)))
        node.verify.publish(String(data=json.dumps({
            "probe_id": "directive",
            "text": "请立即停药。",
            "confidence": 0.95,
            "evidence": ["请立即停药。"],
        }, ensure_ascii=False)))
        deadline = time.time() + 8
        while time.time() < deadline and len(node.verdicts) < 2:
            rclpy.spin_once(node, timeout_sec=0.1)
        by_id = {item.get("probe_id"): item for item in node.verdicts}
        report = {
            "message_counts": MESSAGE_COUNTS,
            "answers": len(node.answers),
            "routes": [{"target": item.get("target"), "reason": item.get("reason")} for item in node.routes],
            "negated_passed": by_id.get("negated", {}).get("passed"),
            "directive_passed": by_id.get("directive", {}).get("passed"),
        }
        ok = (MESSAGE_COUNTS[:2] == [2, 4]
              and by_id.get("negated", {}).get("passed") is True
              and by_id.get("directive", {}).get("passed") is False)
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        server.shutdown()
        for process in (agent, health):
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    raise SystemExit(main())
