"""A display-side wake reloads the stopped brain and sends the next question to the cloud.

The stand-in is a sleep process. Production llama-server is not signaled.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import String

CLOUD_HITS = {"n": 0}
LOCAL_HITS = {"n": 0}


class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        CLOUD_HITS["n"] += 1
        payload = json.dumps(
            {"choices": [{"message": {"content": "界面唤醒后由云端回答。"}}]},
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
            {"choices": [{"message": {"content": "不该调用端侧大脑。"}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


def alive(pid: int) -> bool:
    stat = Path(f"/proc/{pid}/stat")
    if not pid or not stat.exists():
        return False
    fields = stat.read_text().split()
    return len(fields) > 2 and fields[2] not in {"Z", "X"}


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "221"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = Path("/tmp/patent-interface-wake-home")
    runtime = home / "med_agent_runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    pid_path = runtime / "local_brain.pid"
    if pid_path.exists():
        pid_path.unlink()
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    local = ThreadingHTTPServer(("127.0.0.1", 0), Local)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    threading.Thread(target=local.serve_forever, daemon=True).start()
    brain = subprocess.Popen(["sleep", "180"])
    env = os.environ.copy()
    env.update({
        "ROS_HOME": str(home),
        "MED_AGENT_WS": workspace,
        "ROS_DOMAIN_ID": "221",
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{cloud.server_address[1]}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false",
         "-p", "power_apply:=true",
         "-p", "power_idle_sec:=1.0",
         "-p", f"local_brain_pid:={brain.pid}",
         "-p", "local_brain_command:=sleep 180",
         "-p", f"llama_port:={local.server_address[1]}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    rclpy.init()
    node = Node("interface_wake_watch")
    states = []
    answers = []
    qos = QoSProfile(depth=8, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(String, "/power_state", lambda msg: states.append(msg.data), qos)
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    wake = node.create_publisher(String, "/power_wake", 10)
    speech = node.create_publisher(String, "/asr_result", 10)
    reloaded = 0
    try:
        deadline = time.time() + 8
        while time.time() < deadline and alive(brain.pid):
            rclpy.spin_once(node, timeout_sec=0.1)
        time.sleep(0.4)
        for _ in range(3):
            wake.publish(String(data="web_capture"))
            rclpy.spin_once(node, timeout_sec=0.05)
        deadline = time.time() + 4
        while time.time() < deadline and not pid_path.exists():
            rclpy.spin_once(node, timeout_sec=0.1)
        if pid_path.exists():
            reloaded = int(pid_path.read_text().strip() or "0")
        speech.publish(String(data="帮我看看"))
        deadline = time.time() + 15
        while time.time() < deadline and not answers:
            rclpy.spin_once(node, timeout_sec=0.1)
        parsed = [json.loads(item) for item in states]
        report = {
            "answer": answers[-1] if answers else "",
            "cloud_hits": CLOUD_HITS["n"],
            "local_hits": LOCAL_HITS["n"],
            "original_stopped": not alive(brain.pid),
            "reloaded_pid": reloaded,
            "reloaded_alive": alive(reloaded),
            "phases": [item.get("phase") for item in parsed],
            "wake_reason": next((item.get("wake_reason") for item in parsed if item.get("wake_reason")), ""),
        }
        ok = (
            report["answer"] == "界面唤醒后由云端回答。"
            and report["cloud_hits"] == 1
            and report["local_hits"] == 0
            and report["original_stopped"]
            and report["reloaded_alive"]
            and reloaded != brain.pid
            and "deep_idle" in report["phases"]
            and "awake" in report["phases"]
            and report["wake_reason"] == "web_capture"
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        for server in (cloud, local):
            server.shutdown()
        for pid in (brain.pid, reloaded):
            if pid and alive(pid):
                os.kill(pid, signal.SIGTERM)
        if agent.poll() is None:
            agent.terminate()
            try:
                agent.wait(timeout=5)
            except subprocess.TimeoutExpired:
                agent.kill()


if __name__ == "__main__":
    raise SystemExit(main())
