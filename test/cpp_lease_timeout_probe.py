"""A cloud reply that misses the lease is compensated locally and then rejected."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCAL_BODIES: list[str] = []
CLOUD_HITS = {"n": 0}


class SlowCloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        CLOUD_HITS["n"] += 1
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


class FastCloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        CLOUD_HITS["n"] += 1
        payload = json.dumps(
            {"choices": [{"message": {"content": "云端按时返回。"}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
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


def run_case(workspace: str, cloud_url: str, local_port: int, lease: str, home: str, domain: str):
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class RosProbe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_lease_timeout_probe")
            self.answers = []
            self.traces = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/continuity_trace", lambda msg: self.traces.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

    os.environ["ROS_DOMAIN_ID"] = domain
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": domain,
        "ROS_HOME": home,
        "MED_AGENT_WS": workspace,
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": cloud_url,
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    log_path = home + "/agent.log"
    log_file = open(log_path, "w", encoding="utf-8")
    agent = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "rag_enabled:=false",
         "-p", "power_apply:=false",
         "-p", "lease_ttl_sec:=" + lease,
         "-p", f"llama_port:={local_port}"],
        env=env, stdout=log_file, stderr=subprocess.STDOUT)
    if not rclpy.ok():
        rclpy.init(args=None)
    node = RosProbe()
    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        before_local = len(LOCAL_BODIES)
        before_cloud = CLOUD_HITS["n"]
        node.asr.publish(String(data="请详细解释为什么血压140/90需要结合睡眠一起看。"))
        deadline = time.time() + 20
        while time.time() < deadline and not (node.answers and node.traces):
            rclpy.spin_once(node, timeout_sec=0.1)
        node.spin_once_more = time.time() + 0.4
        while time.time() < node.spin_once_more:
            rclpy.spin_once(node, timeout_sec=0.1)
        raw_body = LOCAL_BODIES[-1] if len(LOCAL_BODIES) > before_local else ""
        try:
            body = json.dumps(json.loads(raw_body), ensure_ascii=False) if raw_body else ""
        except json.JSONDecodeError:
            body = raw_body
        trace = node.traces[-1] if node.traces else ""
        return {
            "answer": node.answers[-1] if node.answers else "",
            "cloud_hits": CLOUD_HITS["n"] - before_cloud,
            "local_calls": len(LOCAL_BODIES) - before_local,
            "has_resume": "端云任务续接" in body,
            "has_reject": "merge_reject" in trace,
            "has_compensate": "compensate" in trace,
            "agent_rc": agent.poll(),
            "agent_log": open(log_path, encoding="utf-8", errors="replace").read()[-500:],
        }
    finally:
        node.destroy_node()
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()
        if rclpy.ok():
            rclpy.shutdown()
        log_file.close()
        time.sleep(1.0)


def main() -> int:
    import rclpy

    os.environ["ROS_DOMAIN_ID"] = "184"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    slow = ThreadingHTTPServer(("127.0.0.1", 0), SlowCloud)
    fast = ThreadingHTTPServer(("127.0.0.1", 0), FastCloud)
    local = ThreadingHTTPServer(("127.0.0.1", 0), LocalBrain)
    threading.Thread(target=slow.serve_forever, daemon=True).start()
    threading.Thread(target=fast.serve_forever, daemon=True).start()
    threading.Thread(target=local.serve_forever, daemon=True).start()
    try:
        late = run_case(
            workspace, f"http://127.0.0.1:{slow.server_address[1]}/v1/chat/completions",
            local.server_address[1], "0.4", "/tmp/patent-lease-late-home", "184")
        prompt = run_case(
            workspace, f"http://127.0.0.1:{fast.server_address[1]}/v1/chat/completions",
            local.server_address[1], "12.0", "/tmp/patent-lease-fast-home", "185")
        report = {"late": late, "fast": prompt}
        ok = (
            late["answer"] == "已按端侧检查点继续说明。"
            and "迟到的云端全文" not in late["answer"]
            and late["cloud_hits"] == 1
            and late["local_calls"] == 1
            and late["has_resume"]
            and late["has_reject"]
            and late["has_compensate"]
            and prompt["answer"] == "云端按时返回。"
            and prompt["cloud_hits"] == 1
            and prompt["local_calls"] == 0
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        for server in (slow, fast, local):
            server.shutdown()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
