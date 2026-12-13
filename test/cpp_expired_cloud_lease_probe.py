"""After a cloud lease expires, the edge may take over and the late reply is dropped."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLOUD_HITS = {"n": 0}
LOCAL_HITS = {"n": 0}
CLOUD_STARTED = threading.Event()


class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        CLOUD_HITS["n"] += 1
        CLOUD_STARTED.set()
        time.sleep(1.2)
        payload = json.dumps(
            {"choices": [{"message": {"content": "迟到的云端全文。"}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


class Local(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        LOCAL_HITS["n"] += 1
        payload = json.dumps(
            {"choices": [{"message": {"content": "端侧已接管过期租约。"}}]},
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
            super().__init__("cpp_expired_cloud_lease_probe")
            self.answers = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

    os.environ["ROS_DOMAIN_ID"] = "191"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    local = ThreadingHTTPServer(("127.0.0.1", 0), Local)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    threading.Thread(target=local.serve_forever, daemon=True).start()
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "191",
        "ROS_HOME": "/tmp/patent-expired-cloud-lease-home",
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
         "-p", "lease_ttl_sec:=0.4",
         "-p", f"llama_port:={local.server_address[1]}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init(args=None)
    node = Probe()
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        node.asr.publish(String(data="请详细解释为什么需要把睡眠和饮食一起看。"))
        if not CLOUD_STARTED.wait(8):
            print(json.dumps({"status": "failed", "error": "cloud task did not start"}, ensure_ascii=False))
            return 1
        time.sleep(0.6)
        node.asr.publish(String(data="设备自检"))
        deadline = time.time() + 12
        while time.time() < deadline and not any("jetson-orin-nano" in item for item in node.answers):
            rclpy.spin_once(node, timeout_sec=0.1)
        time.sleep(1.0)
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.05)
        report = {
            "answers": node.answers,
            "cloud_hits": CLOUD_HITS["n"],
            "local_hits": LOCAL_HITS["n"],
        }
        ok = (
            report["cloud_hits"] == 1
            and report["local_hits"] == 0
            and any("jetson-orin-nano" in item for item in report["answers"])
            and "迟到的云端全文。" not in report["answers"]
            and "上一个云端任务还在租约内" not in "".join(report["answers"])
        )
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
