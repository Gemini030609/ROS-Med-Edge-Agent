"""After a cloud failure, the local brain request must include the resume suffix."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCAL_BODIES: list[str] = []
CLOUD_HITS = {"n": 0}


class CloudDown(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        CLOUD_HITS["n"] += 1
        payload = b'{"error":"unavailable"}'
        self.send_response(503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


class LocalBrain(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        LOCAL_BODIES.append(self.rfile.read(length).decode("utf-8", errors="replace"))
        payload = json.dumps(
            {"choices": [{"message": {"content": "已按端侧检查点继续说明。"}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


class Probe(Node := object):
    pass


def main() -> int:
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class RosProbe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_resume_suffix_probe")
            self.answers = []
            self.routes = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/edge_route_decision", lambda msg: self.routes.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

        def spin_for(self, seconds: float) -> None:
            deadline = time.time() + seconds
            while time.time() < deadline:
                rclpy.spin_once(self, timeout_sec=0.1)

    os.environ["ROS_DOMAIN_ID"] = "179"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), CloudDown)
    local = ThreadingHTTPServer(("127.0.0.1", 0), LocalBrain)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    threading.Thread(target=local.serve_forever, daemon=True).start()
    env = os.environ.copy()
    env.update({
        "ROS_HOME": "/tmp/patent-resume-suffix-home",
        "MED_AGENT_WS": workspace,
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{cloud.server_address[1]}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "rag_enabled:=false",
         "-p", "power_apply:=false",
         "-p", f"llama_port:={local.server_address[1]}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = RosProbe()
    try:
        node.spin_for(2.0)
        node.asr.publish(String(data="请详细解释为什么血压140/90需要结合睡眠一起看。"))
        deadline = time.time() + 20
        while time.time() < deadline and not (node.answers and LOCAL_BODIES and node.routes):
            rclpy.spin_once(node, timeout_sec=0.1)
        node.spin_for(0.5)
        body = ""
        if LOCAL_BODIES:
            try:
                body = json.dumps(json.loads(LOCAL_BODIES[-1]), ensure_ascii=False)
            except json.JSONDecodeError:
                body = LOCAL_BODIES[-1]
        report = {
            "local_calls": len(LOCAL_BODIES),
            "cloud_hits": CLOUD_HITS["n"],
            "has_resume": "端云任务续接" in body,
            "has_trend": "血压趋势:偏高" in body or "血压趋势" in body,
            "route": node.routes[-1] if node.routes else "",
            "snippet": body[:240],
            "answer": node.answers[-1] if node.answers else "",
        }
        ok = report["has_resume"] and report["has_trend"] and report["answer"] == "已按端侧检查点继续说明。"
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        cloud.shutdown()
        local.shutdown()
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()


if __name__ == "__main__":
    raise SystemExit(main())
