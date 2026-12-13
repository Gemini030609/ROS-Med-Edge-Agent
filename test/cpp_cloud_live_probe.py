"""Drive the C++ agent through a real cloud model and check the privacy barrier.

The API key is read from stdin and kept in the agent process environment.
Nothing in the printed report includes the key, the phone number, or the raw
blood-pressure reading.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.error
import urllib.request

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


PHONE = "13812345678"
BP = "148/92"
QUESTION = (
    "请详细解释为什么需要把运动、饮食和睡眠放在一起看。"
    "如果一方面睡眠不足，另一方面日常活动也少，应先从哪一项观察。"
    f"联系手机{PHONE}，近期血压{BP}。"
)

OBSERVED = {
    "calls": 0,
    "authorization_present": False,
    "phone_in_request": False,
    "exact_bp_in_request": False,
    "phone_left_on_device": False,
    "bp_sent_as_interval": False,
    "upstream_status": 0,
    "upstream_error": "",
}


class Proxy(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        text = body.decode("utf-8", errors="replace")
        try:
            visible = json.dumps(json.loads(text), ensure_ascii=False)
        except json.JSONDecodeError:
            visible = text
        authorization = self.headers.get("Authorization", "")
        OBSERVED["calls"] += 1
        OBSERVED["authorization_present"] = authorization.startswith("Bearer ") and len(authorization) > 16
        OBSERVED["phone_in_request"] = PHONE in visible
        OBSERVED["exact_bp_in_request"] = BP in visible
        OBSERVED["phone_left_on_device"] = "手机号留在端侧" in visible
        # The barrier rewrites the exact reading into a band, e.g. 血压（偏高区间）.
        OBSERVED["bp_sent_as_interval"] = ("血压（偏高区间）" in visible
                                           or "血压（偏低区间）" in visible
                                           or "血压（大致正常区间）" in visible)
        request = urllib.request.Request(
            os.environ.get("CLOUD_UPSTREAM", "https://api.deepseek.com/v1/chat/completions"),
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": authorization,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=70) as response:
                payload = response.read()
                status = response.status
        except urllib.error.HTTPError as error:
            payload = error.read()
            status = error.code
        except Exception as error:  # noqa: BLE001 - report the failure class only
            OBSERVED["upstream_error"] = type(error).__name__ + ": " + str(error)[:180]
            payload = json.dumps({"error": type(error).__name__}).encode()
            status = 502
        OBSERVED["upstream_status"] = status
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


class Probe(Node):
    def __init__(self) -> None:
        super().__init__("cpp_cloud_live_probe")
        self.routes = []
        self.answers = []
        self.traces = []
        self.create_subscription(String, "/edge_route_decision",
                                 lambda msg: self.routes.append(json.loads(msg.data)), 10)
        self.create_subscription(String, "/text_response",
                                 lambda msg: self.answers.append(msg.data), 10)
        self.create_subscription(String, "/continuity_trace",
                                 lambda msg: self.traces.append(json.loads(msg.data)), 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)


def main() -> int:
    key = sys.stdin.readline().strip() or os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        print(json.dumps({"status": "failed", "reason": "missing_api_key"}, ensure_ascii=False))
        return 2
    os.environ["ROS_DOMAIN_ID"] = os.environ.get("ROS_DOMAIN_ID", "142")
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-cloud-live-home"
    os.makedirs(home, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = os.environ.copy()
    env.update({
        "ROS_HOME": home,
        "MED_AGENT_WS": workspace,
        "DEEPSEEK_API_KEY": key,
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{port}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    binary = os.path.join(workspace, "install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node")
    process = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "network_quality:=good",
         "-p", "rag_enabled:=false",
         "-p", "power_apply:=false",
         "-p", "stream_enabled:=true"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    rclpy.init(args=None)
    node = Probe()
    report: dict = {}
    try:
        node.spin_for(2.5)
        started = time.monotonic()
        node.asr.publish(String(data=QUESTION))
        retried = False
        deadline = time.time() + 80
        while time.time() < deadline and not (node.answers and node.routes):
            rclpy.spin_once(node, timeout_sec=0.1)
            if (not retried and OBSERVED["calls"] == 0 and not node.answers
                    and time.monotonic() - started > 6):
                retried = True
                node.asr.publish(String(data=QUESTION))
        answer = node.answers[-1] if node.answers else ""
        route = node.routes[-1] if node.routes else {}
        notes = []
        if node.traces:
            for event in node.traces[-1].get("events", []):
                kind = event.get("type") or event.get("op") or event.get("event")
                if kind:
                    notes.append(kind)
        report = {
            "status": "failed",
            "route_target": route.get("target"),
            "route_reason": route.get("reason"),
            "privacy": route.get("privacy"),
            "answer_chars": len(answer),
            "answer_head": answer[:80].replace(PHONE, "[手机号]").replace(BP, "[血压]"),
            "phone_echoed_in_answer": PHONE in answer,
            "exact_bp_echoed_in_answer": BP in answer,
            "cloud_calls": OBSERVED["calls"],
            "authorization_present": OBSERVED["authorization_present"],
            "phone_in_request": OBSERVED["phone_in_request"],
            "exact_bp_in_request": OBSERVED["exact_bp_in_request"],
            "phone_left_on_device": OBSERVED["phone_left_on_device"],
            "bp_sent_as_interval": OBSERVED["bp_sent_as_interval"],
            "upstream_status": OBSERVED["upstream_status"],
            "upstream_error": OBSERVED["upstream_error"],
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
            "trace_events": notes[-8:],
        }
        ok = (
            route.get("target") == "cloud"
            and OBSERVED["calls"] >= 1
            and OBSERVED["upstream_status"] == 200
            and OBSERVED["authorization_present"]
            and not OBSERVED["phone_in_request"]
            and not OBSERVED["exact_bp_in_request"]
            and OBSERVED["phone_left_on_device"]
            and OBSERVED["bp_sent_as_interval"]
            and len(answer) >= 40
            and PHONE not in answer
            and BP not in answer
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        server.shutdown()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == "__main__":
    raise SystemExit(main())
