"""Medium complexity goes to the cloud only on an excellent network."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLOUD_HITS = {"n": 0}
TEXT = "今天想聊聊白天的作息、吃饭时间和散步安排，请按早晨、中午、傍晚三部分整理成一段说明，并指出哪一段最适合安排休息，方便全家人一起对照着看，也顺便写下出门前要带的东西。"


class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        CLOUD_HITS["n"] += 1
        payload = json.dumps(
            {"choices": [{"message": {"content": "优网下的中等复杂度说明。"}}]},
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
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_excellent_medium_probe")
            self.answers = []
            self.routes = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/edge_route_decision", lambda msg: self.routes.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

    os.environ["ROS_DOMAIN_ID"] = "194"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "194",
        "ROS_HOME": "/tmp/patent-excellent-medium-home",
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
         "-p", "network_quality:=excellent",
         "-p", "lease_ttl_sec:=12.0"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.asr.publish(String(data=TEXT))
        deadline = time.time() + 12
        while time.time() < deadline and not (node.answers and node.routes):
            rclpy.spin_once(node, timeout_sec=0.1)
        route = json.loads(node.routes[-1]) if node.routes else {}
        report = {
            "chars": len(TEXT),
            "score": route.get("complexity"),
            "target": route.get("target"),
            "reason": route.get("reason"),
            "privacy": route.get("privacy"),
            "answer": node.answers[-1] if node.answers else "",
            "cloud_hits": CLOUD_HITS["n"],
        }
        score = float(report["score"]) if report["score"] is not None else -1
        ok = (
            80 < report["chars"] <= 160
            and 0.35 <= score < 0.65
            and report["privacy"] == "low"
            and report["target"] == "cloud"
            and report["reason"] == "中等复杂度、低隐私且优网，上云前经过隐私屏障"
            and report["cloud_hits"] == 1
            and report["answer"] == "优网下的中等复杂度说明。"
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
