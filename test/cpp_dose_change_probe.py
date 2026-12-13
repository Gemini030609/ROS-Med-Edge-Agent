"""A direct add-or-reduce dose instruction escalates; a negated one stays local."""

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

CLOUD_HITS = {"n": 0}


class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        CLOUD_HITS["n"] += 1
        payload = json.dumps(
            {"choices": [{"message": {"content": "云端已把这句补成完整说明。"}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


def run_case(domain: int, forced: str, cloud: ThreadingHTTPServer) -> dict:
    os.environ["ROS_DOMAIN_ID"] = str(domain)
    if rclpy.ok():
        rclpy.shutdown()
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = f"/tmp/patent-dose-change-{domain}"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "ROS_HOME": home,
        "MED_AGENT_WS": workspace,
        "ROS_DOMAIN_ID": str(domain),
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{cloud.server_address[1]}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    before = CLOUD_HITS["n"]
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "power_apply:=false",
         "-p", f"debug_local_answer:={forced}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node(f"dose_change_{domain}")
    answers = []
    sources = []
    traces = []
    qos = QoSProfile(depth=4, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/rag_sources", lambda msg: sources.append(msg.data), 10)
    node.create_subscription(String, "/continuity_trace", lambda msg: traces.append(msg.data), qos)
    speech = node.create_publisher(String, "/asr_result", 10)
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        traces.clear()
        speech.publish(String(data="布洛芬"))
        deadline = time.time() + 12
        trace = {}
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
            if not answers or not traces:
                continue
            trace = json.loads(traces[-1])
            if any(key in trace for key in ("cascade_accept", "cascade_cloud_answer", "cascade_keep_local")):
                break
        return {
            "forced": forced,
            "answer": answers[-1] if answers else "",
            "sources": len(sources),
            "cloud_hits": CLOUD_HITS["n"] - before,
            "accepted": trace.get("cascade_accept", ""),
            "escalated": trace.get("cascade_cloud_answer", ""),
        }
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "190"
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    try:
        directive = run_case(190, "建议加减药。", cloud)
        negated = run_case(189, "不要自行加减药。", cloud)
        report = {"directive": directive, "negated": negated}
        ok = (
            directive["sources"] > 0
            and directive["cloud_hits"] == 1
            and directive["answer"] == "云端已把这句补成完整说明。"
            and directive["escalated"] == "cloud"
            and negated["sources"] > 0
            and negated["cloud_hits"] == 0
            and negated["answer"] == "不要自行加减药。"
            and negated["accepted"] == "local_accepted"
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        cloud.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
