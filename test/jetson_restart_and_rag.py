#!/usr/bin/env python3
"""Restart the C++ agent and then ask a graph-backed question.

The first process records a local reminder. The second process must restore
that task from the append-only log before any new request, then answer a
hypertension question with a knowledge-graph source and a local model reply.
"""
import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import String


QUESTION = "高血压有哪些常见症状，可能涉及哪些药物？"


class Probe(Node):
    def __init__(self):
        super().__init__("restart_rag_probe")
        self.responses = []
        self.sources = []
        self.traces = []
        self.ready = []
        durable = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                             durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.create_subscription(String, "/text_response", lambda m: self.responses.append(m.data), 10)
        self.create_subscription(String, "/rag_sources", lambda m: self.sources.append(m.data), 10)
        self.create_subscription(String, "/continuity_trace", lambda m: self.traces.append(m.data), durable)
        self.create_subscription(String, "/edge_agent_status", lambda m: self.ready.append(m.data), durable)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def wait(self, predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)
            if predicate():
                return True
        return False


def start(binary, env):
    return subprocess.Popen([binary], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()


def main():
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    binary = os.path.join(workspace, "install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node")
    env = os.environ.copy()
    env["ROS_DOMAIN_ID"] = os.environ.get("ROS_DOMAIN_ID", "98")
    env["ROS_HOME"] = "/tmp/med-agent-restart-rag"
    env["MED_AGENT_WS"] = workspace
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    rclpy.init()
    node = Probe()
    first = start(binary, env)
    result = {}
    try:
        if not node.wait(lambda: any("ready" in item for item in node.ready), 8):
            raise AssertionError("agent did not become ready")
        node.asr.publish(String(data="提醒我晚上八点喝水"))
        if not node.wait(lambda: node.responses and node.traces, 8):
            raise AssertionError("first reminder was not recorded")
        original = json.loads(node.traces[-1])
        task_id = original.get("task_id")
        if not task_id or original.get("user_text") != "提醒我晚上八点喝水":
            raise AssertionError(original)
        stop(first)
        node.traces.clear()
        node.responses.clear()
        node.ready.clear()
        second = start(binary, env)
        try:
            if not node.wait(lambda: any(json.loads(item).get("task_id") == task_id and
                                          json.loads(item).get("restored_events", 0) > 0
                                          for item in node.traces), 8):
                raise AssertionError({"restored": [json.loads(item) for item in node.traces]})
            restored = json.loads(node.traces[-1])
            result["restart"] = {
                "task_id": task_id,
                "user_text": restored.get("user_text"),
                "restored_events": restored.get("restored_events"),
                "replay_error": restored.get("replay_error"),
            }
            node.asr.publish(String(data=QUESTION))
            if not node.wait(lambda: node.sources and len(node.responses) >= 1, 100):
                raise AssertionError("graph question produced no grounded answer")
            sources = json.loads(node.sources[-1])
            if not any(item.get("kind") == "knowledge_graph" for item in sources):
                raise AssertionError({"sources": sources})
            answer = node.responses[-1]
            if "高血压" not in answer or "暂时无法" in answer:
                raise AssertionError(answer)
            result["rag"] = {"sources": sources, "answer": answer[:400]}
        finally:
            stop(second)
        result["status"] = "passed"
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        stop(first)
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
