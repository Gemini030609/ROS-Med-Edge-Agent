"""Check category-duplicate blocking on the structured and voice paths."""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


class Probe(Node):
    def __init__(self) -> None:
        super().__init__("cpp_duplicate_medication_probe")
        self.decisions = []
        self.answers = []
        self.create_subscription(
            String, "/medication_safety_decision",
            lambda msg: self.decisions.append(json.loads(msg.data)), 10)
        self.create_subscription(
            String, "/text_response",
            lambda msg: self.answers.append(msg.data), 10)
        self.medication = self.create_publisher(String, "/medication_safety_request", 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def spin_for(self, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            rclpy.spin_once(self, timeout_sec=0.05)


def start(binary: str, args: list[str], env: dict) -> subprocess.Popen:
    return subprocess.Popen([binary, *args], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = os.environ.get("ROS_DOMAIN_ID", "146")
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-duplicate-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_HOME": home, "MED_AGENT_WS": workspace})
    rules = workspace + "/src/med_agent/config/medication_safety_rules.json"
    lib = workspace + "/install/med_agent_cpp/lib/med_agent_cpp"
    health = start(lib + "/health_runtime_cpp_node", [
        "--ros-args", "-p", "rules_path:=" + rules,
        "-p", "audit_log_path:=" + home + "/audit.jsonl",
    ], env)
    agent = start(lib + "/agent_cpp_node", [
        "--ros-args", "-p", "rag_enabled:=false", "-p", "power_apply:=false",
    ], env)
    rclpy.init(args=None)
    node = Probe()
    try:
        node.spin_for(2.0)
        node.medication.publish(String(data=json.dumps({
            "drug": "布洛芬",
            "dose_mg": 200,
            "frequency_per_day": 1,
            "patient": {"current_medications": ["萘普生"]},
        }, ensure_ascii=False)))
        node.asr.publish(String(data="提醒我晚上八点吃布洛芬200mg，我还在吃萘普生"))
        deadline = time.time() + 12
        while time.time() < deadline and not (node.decisions and node.answers):
            rclpy.spin_once(node, timeout_sec=0.1)
        decision = node.decisions[-1] if node.decisions else {}
        answer = node.answers[-1] if node.answers else ""
        rules_hit = {item.get("rule") for item in decision.get("violations", [])}
        report = {
            "structured_allowed": decision.get("allowed"),
            "structured_rules": sorted(rules_hit),
            "voice_answer": answer,
        }
        ok = (decision.get("allowed") is False
              and "duplicate_medication" in rules_hit
              and "同类" in answer
              and "萘普生" in answer)
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        for process in (health, agent):
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    raise SystemExit(main())
