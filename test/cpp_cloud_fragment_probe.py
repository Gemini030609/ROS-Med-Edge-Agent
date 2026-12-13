"""A live cloud reply advances the cloud clock and updates the checkpoint."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import String

CLOUD_TEXT = "云端续写已完成。"


class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        payload = json.dumps(
            {"choices": [{"message": {"content": CLOUD_TEXT}}]},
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
    os.environ["ROS_DOMAIN_ID"] = "186"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-cloud-fragment-home"
    os.makedirs(home, exist_ok=True)
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "186",
        "ROS_HOME": home,
        "MED_AGENT_WS": workspace,
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{cloud.server_address[1]}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false", "-p", "lease_ttl_sec:=12.0",
         "-p", "network_quality:=excellent"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("cpp_cloud_fragment_probe")
    answers = []
    traces = []
    qos = QoSProfile(depth=8, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/continuity_trace", lambda msg: traces.append(json.loads(msg.data)), qos)
    speech = node.create_publisher(String, "/asr_result", 10)
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        traces.clear()
        speech.publish(String(data="请详细解释为什么需要复查。"))
        deadline = time.time() + 12
        trace = {}
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
            if not answers:
                continue
            for item in reversed(traces):
                if CLOUD_TEXT in item.get("partial", ""):
                    trace = item
                    break
            if trace:
                break
        partial = trace.get("partial", "")
        checkpoint = trace.get("checkpoint", {})
        vector = trace.get("vector", {})
        report = {
            "answer": answers[-1] if answers else "",
            "partial": partial,
            "offset": checkpoint.get("offset"),
            "cloud_clock": vector.get("cloud"),
            "fragments": len(trace.get("fragments", [])),
        }
        ok = (
            report["answer"] == CLOUD_TEXT
            and partial == CLOUD_TEXT
            and report["offset"] == len(partial.encode("utf-8"))
            and int(report["cloud_clock"]) >= 1
            and report["fragments"] == 1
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
