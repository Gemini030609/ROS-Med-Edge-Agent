#!/usr/bin/env python3
"""ROS black-box checks for C++ Agent graph retrieval and medication HITL."""
import json
import os
import subprocess
import sys
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


class Probe(Node):
    def __init__(self):
        super().__init__("cpp_agent_graph_hitl_probe")
        self.sources = []
        self.responses = []
        self.hitl_requests = []
        self.hitl_results = []
        self.status = []
        self.create_subscription(String, "/rag_sources", lambda m: self.sources.append(m.data), 20)
        self.create_subscription(String, "/text_response", lambda m: self.responses.append(m.data), 20)
        self.create_subscription(String, "/hitl_approval_request", lambda m: self.hitl_requests.append(m.data), 20)
        self.create_subscription(String, "/hitl_approval_result", lambda m: self.hitl_results.append(m.data), 20)
        self.create_subscription(
            String, "/edge_agent_status", lambda m: self.status.append(m.data),
            rclpy.qos.QoSProfile(depth=1, reliability=rclpy.qos.ReliabilityPolicy.RELIABLE,
                                 durability=rclpy.qos.DurabilityPolicy.TRANSIENT_LOCAL))
        self.input = self.create_publisher(String, "/asr_result", 10)
        self.interrupt = self.create_publisher(String, "/asr_interrupt", 10)
        self.approval = self.create_publisher(String, "/hitl_approval", 10)

    def wait_for(self, predicate, timeout=8.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rclpy.spin_once(self, timeout_sec=0.05)
            if predicate():
                return True
        return False

    def send(self, publisher, data):
        publisher.publish(String(data=data))
        time.sleep(0.2)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: cpp_agent_graph_hitl_probe.py /path/to/agent_cpp_node")
    log_path = "/tmp/cpp_agent_graph_hitl.log"
    home = "/tmp/cpp-agent-graph-hitl-home"
    for stale in (home,):
        subprocess.run(["rm", "-rf", stale], check=False)
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_HOME": home})
    process = subprocess.Popen(
        [sys.argv[1], "--ros-args", "-p", "hitl_reminder_confirm:=true",
         "-p", "power_apply:=false"],
        stdout=open(log_path, "w"), stderr=subprocess.STDOUT, env=env)
    rclpy.init()
    node = Probe()
    checks = []
    try:
        if not node.wait_for(lambda: any("ready" in item for item in node.status), 10):
            raise AssertionError("C++ Agent did not publish ready status")
        checks.append("ready")

        node.send(node.input, "高血压有哪些常见症状，可能涉及哪些药物？")
        if not node.wait_for(lambda: len(node.sources) >= 1, 8):
            raise AssertionError("no RAG source event")
        graph_sources = [json.loads(item) for item in node.sources]
        if not any(any(source.get("kind") == "knowledge_graph" for source in event) for event in graph_sources):
            raise AssertionError({"sources": graph_sources})
        if not node.wait_for(lambda: len(node.responses) >= 1, 100):
            raise AssertionError("no Agent response")
        checks.append("lexical_rag_plus_graph")

        node.send(node.input, "请每天晚上8点提醒我服用氨氯地平")
        if not node.wait_for(lambda: len(node.hitl_requests) >= 1, 8):
            raise AssertionError("medication reminder did not request HITL")
        request = json.loads(node.hitl_requests[-1])
        if request.get("action") != "schedule_reminder" or not request.get("payload", {}).get("medication"):
            raise AssertionError({"hitl_request": request})
        checks.append("medication_hitl_request")

        node.send(node.approval, json.dumps({"request_id": request["request_id"], "approved": True}, ensure_ascii=False))
        if not node.wait_for(lambda: len(node.hitl_results) >= 1, 8):
            raise AssertionError("HITL result missing")
        result = json.loads(node.hitl_results[-1])
        if result.get("status") != "approved" or not result.get("approved"):
            raise AssertionError({"hitl_result": result})
        checks.append("medication_hitl_approved")
        print(json.dumps({"status": "passed", "checks": checks}, ensure_ascii=False))
    finally:
        node.destroy_node()
        rclpy.shutdown()
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
        if checks != ["ready", "lexical_rag_plus_graph", "medication_hitl_request", "medication_hitl_approved"]:
            try:
                with open("/tmp/cpp_agent_graph_hitl.log", encoding="utf-8", errors="replace") as handle:
                    sys.stderr.write(handle.read()[-4000:])
            except OSError:
                pass


if __name__ == "__main__":
    main()
