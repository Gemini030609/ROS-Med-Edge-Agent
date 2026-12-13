"""A simple cue pulls a long utterance back below the cloud threshold."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TEXT = (
    "今天想把白天的作息、吃饭、散步、喝水和午休按顺序说清楚，请分成早晨、午前、中午、午后、傍晚五段来写，"
    "每段只用一两句，说明适合做什么、不适合做什么，以及出门前后怎样安排，方便全家人一起对照，也留下一段可以明天继续补充的空白。"
    "明天再按同样的五段把晚上的休息、洗漱和睡前阅读补上，仍然不要写成医疗结论。写得再短一点，方便朗读吧。几点"
)
CLOUD_HITS = {"n": 0}


class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        CLOUD_HITS["n"] += 1
        payload = json.dumps(
            {"choices": [{"message": {"content": "不该上云"}}]},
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
        payload = json.dumps(
            {"choices": [{"message": {"content": "简单词把这句话留在端侧。"}}]},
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
    os.environ["ROS_DOMAIN_ID"] = "202"
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    class Probe(Node):
        def __init__(self) -> None:
            super().__init__("cpp_simple_cue_probe")
            self.answers = []
            self.routes = []
            self.create_subscription(String, "/text_response", lambda msg: self.answers.append(msg.data), 10)
            self.create_subscription(String, "/edge_route_decision", lambda msg: self.routes.append(msg.data), 10)
            self.asr = self.create_publisher(String, "/asr_result", 10)

    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    local = ThreadingHTTPServer(("127.0.0.1", 0), Local)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    threading.Thread(target=local.serve_forever, daemon=True).start()
    home = "/tmp/patent-simple-cue-home"
    os.makedirs(home, exist_ok=True)
    kb = Path(home) / "ws" / "src" / "med_agent" / "knowledge_base"
    kb.mkdir(parents=True, exist_ok=True)
    (kb / "note.md").write_text(TEXT + "\n", encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "ROS_DOMAIN_ID": "202",
        "ROS_HOME": home,
        "MED_AGENT_WS": str(Path(home) / "ws"),
        "DEEPSEEK_API_KEY": "probe",
        "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{cloud.server_address[1]}/v1/chat/completions",
        "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
    })
    binary = workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    agent = subprocess.Popen(
        [binary, "--ros-args",
         "-p", "rag_enabled:=true",
         "-p", "power_apply:=false",
         "-p", f"llama_port:={local.server_address[1]}"],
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
            "answer": node.answers[-1] if node.answers else "",
            "cloud_hits": CLOUD_HITS["n"],
        }
        score = float(report["score"]) if report["score"] is not None else -1
        ok = (
            report["chars"] > 160
            and abs(score - 0.40) < 1e-4
            and report["target"] == "local"
            and report["reason"] == "默认端侧推理"
            and report["cloud_hits"] == 0
            and report["answer"] == "简单词把这句话留在端侧。"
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
