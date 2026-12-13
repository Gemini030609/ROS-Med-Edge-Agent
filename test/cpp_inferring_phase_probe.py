"""The task phase is inferring while the local brain is generating."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Local(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        time.sleep(0.7)
        payload = json.dumps(
            {"choices": [{"message": {"content": "端侧正在说明。"}}]},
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
    os.environ["ROS_DOMAIN_ID"] = "198"
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_inferring_phase_probe")
            self.answers = []
            self.phases = []
            qos = QoSProfile(depth=10, reliability=ReliabilityPolicy.RELIABLE,
                             durability=DurabilityPolicy.TRANSIENT_LOCAL)
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/continuity_trace", self.on_trace, qos)
            self.asr = self.create_publisher(String, "/asr_result", 10)

        def on_trace(self, msg: String) -> None:
            try:
                phase = json.loads(msg.data).get("saga_phase")
            except json.JSONDecodeError:
                return
            if phase:
                self.phases.append(phase)

    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    local = ThreadingHTTPServer(("127.0.0.1", 0), Local)
    threading.Thread(target=local.serve_forever, daemon=True).start()
    home = "/tmp/patent-inferring-phase-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "198",
        "ROS_HOME": home,
        "MED_AGENT_WS": workspace,
    })
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "rag_enabled:=false",
         "-p", "power_apply:=false",
         "-p", "network_quality:=offline",
         "-p", f"llama_port:={local.server_address[1]}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.asr.publish(String(data="帮我看看"))
        deadline = time.time() + 10
        while time.time() < deadline and not (node.answers and node.phases and node.phases[-1] == "complete"):
            rclpy.spin_once(node, timeout_sec=0.05)
        stop = time.time() + 0.3
        while time.time() < stop:
            rclpy.spin_once(node, timeout_sec=0.05)
        report = {
            "phases": node.phases,
            "answer": node.answers[-1] if node.answers else "",
        }
        ok = (
            "inferring" in report["phases"]
            and report["phases"][-1] == "complete"
            and report["phases"].index("inferring") < report["phases"].index("complete")
            and report["answer"] == "端侧正在说明。"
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
