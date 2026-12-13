"""The slow path must carry the latest health-event packet into a cloud request."""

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

CLOUD_BODIES: list[str] = []


class Stub(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        CLOUD_BODIES.append(self.rfile.read(length).decode("utf-8", errors="replace"))
        payload = json.dumps(
            {"choices": [{"message": {"content": "结合最近的健康事件来看，先观察血压和睡眠。"}}]},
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
        super().__init__("cpp_timeline_context_probe")
        self.event_id = ""
        self.answers = []
        self.create_subscription(String, "/health_event_timeline", self.on_timeline, 30)
        self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
        self.events = self.create_publisher(String, "/health_event_input", 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def on_timeline(self, msg: String) -> None:
        payload = json.loads(msg.data)
        event_id = payload.get("context_packet", {}).get("event_id", "")
        if event_id:
            self.event_id = event_id

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "168"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = os.environ.copy()
    env.update({
        "ROS_HOME": "/tmp/patent-timeline-context-home",
        "MED_AGENT_WS": workspace,
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{port}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    lib = workspace + "/install/med_agent_cpp/lib/med_agent_cpp"
    health = subprocess.Popen(
        [lib + "/health_runtime_cpp_node", "--ros-args",
         "-p", "rules_path:=" + workspace + "/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=" + env["ROS_HOME"] + "/audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    agent = subprocess.Popen(
        [lib + "/agent_cpp_node", "--ros-args", "-p", "rag_enabled:=false", "-p", "power_apply:=false"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        node.spin_for(2.0)
        now_ms = time.time() * 1000.0
        node.events.publish(String(data=json.dumps({
            "modality": "voice", "local_ts": now_ms, "timestamp_unit": "ms",
            "clock_offset_ms": 0, "device_id": "probe",
            "payload": {"marker": "timeline-secret-176"},
        })))
        deadline = time.time() + 8
        while time.time() < deadline and not node.event_id:
            node.events.publish(String(data=json.dumps({
                "modality": "voice", "local_ts": now_ms, "timestamp_unit": "ms",
                "clock_offset_ms": 0, "device_id": "probe",
                "payload": {"marker": "timeline-secret-176"},
            })))
            node.spin_for(0.3)
        node.spin_for(0.5)
        node.asr.publish(String(data="请详细解释为什么要结合近期血压看睡眠。"))
        deadline = time.time() + 20
        while time.time() < deadline and not (node.answers and CLOUD_BODIES):
            rclpy.spin_once(node, timeout_sec=0.1)
        body = CLOUD_BODIES[-1] if CLOUD_BODIES else ""
        try:
            visible = json.dumps(json.loads(body), ensure_ascii=False) if body else ""
        except json.JSONDecodeError:
            visible = body
        report = {
            "event_id": node.event_id,
            "packet_in_cloud": bool(node.event_id) and node.event_id in visible and "近期多模态健康事件" in visible,
            "raw_marker_in_cloud": "timeline-secret-176" in visible,
            "answer": node.answers[-1] if node.answers else "",
        }
        ok = bool(node.event_id) and report["packet_in_cloud"] and not report["raw_marker_in_cloud"]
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
