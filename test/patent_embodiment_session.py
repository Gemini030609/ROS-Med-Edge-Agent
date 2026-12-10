#!/usr/bin/env python3
"""Exercise patent embodiments 1 and 2 on the C++ agent.

Embodiment 1 must close a medication reminder without calling a brain.
Embodiment 2 must reject a bad cloud packet, compensate to the local brain,
and reject the same packet again after the cloud lease is released.
"""
import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import String


REMINDER = "提醒我晚上八点吃降压药"
COMPLEX = (
    "请对比分析近一个月早晚血压和空腹血糖的变化，写一份详细解释，"
    "一方面看下降趋势，另一方面判断是否需要调整随访频率。"
    "如果两方面结论不一致，请说明还要补充哪些记录。"
)


class Probe(Node):
    def __init__(self):
        super().__init__("patent_embodiment_probe")
        self.responses = []
        self.cards = []
        self.traces = []
        self.routes = []
        durable = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                             durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.create_subscription(String, "/text_response", lambda m: self.responses.append(m.data), 10)
        self.create_subscription(String, "/reminder_card", lambda m: self.cards.append(m.data), 10)
        self.create_subscription(String, "/continuity_trace", lambda m: self.traces.append(m.data), durable)
        self.create_subscription(String, "/edge_route_decision", lambda m: self.routes.append(m.data), 10)
        self.asr = self.create_publisher(String, "/asr_result", 10)

    def wait(self, predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rclpy.spin_once(self, timeout_sec=0.1)
            if predicate():
                return True
        return False


def main():
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    binary = os.path.join(workspace, "install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node")
    env = os.environ.copy()
    env["ROS_DOMAIN_ID"] = os.environ.get("ROS_DOMAIN_ID", "94")
    env["ROS_HOME"] = "/tmp/med-agent-patent-embodiment"
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    process = subprocess.Popen([
        binary, "--ros-args",
        "-p", "network_quality:=excellent",
        "-p", "demonstrate_handoff_break:=true",
        "-p", "rag_enabled:=false",
    ], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Probe()
    result = {}
    try:
        time.sleep(1.5)
        started = time.monotonic()
        node.asr.publish(String(data=REMINDER))
        if not node.wait(lambda: node.responses and node.cards and node.traces, 8):
            raise AssertionError({"reminder_timeout": {"responses": node.responses, "cards": node.cards, "traces": node.traces}})
        reminder_trace = json.loads(node.traces[-1])
        reminder_types = reminder_trace.get("event_types", [])
        if reminder_trace.get("called_brain") is not False:
            raise AssertionError(reminder_trace)
        if "begin" not in reminder_types or "complete" not in reminder_types:
            raise AssertionError(reminder_types)
        if reminder_types.index("begin") > reminder_types.index("complete"):
            raise AssertionError(reminder_types)
        card = json.loads(node.cards[-1])
        if card.get("kind") != "reminder" or card.get("leaves_device") is not False:
            raise AssertionError(card)
        if "已设置" not in node.responses[-1]:
            raise AssertionError(node.responses[-1])
        result["embodiment_1"] = {
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
            "speech": node.responses[-1],
            "card": card,
            "events": reminder_types,
            "called_brain": False,
        }
        before = len(node.responses)
        node.asr.publish(String(data=COMPLEX))
        if not node.wait(lambda: len(node.responses) > before and len(node.traces) > 1, 100):
            raise AssertionError("embodiment 2 produced no local continuation")
        handoff = json.loads(node.traces[-1])
        events = handoff.get("event_types", [])
        if events.count("merge_reject") < 2 or "compensate" not in events:
            raise AssertionError(events)
        if "续接" not in handoff.get("resume_suffix", ""):
            raise AssertionError(handoff.get("resume_suffix"))
        if not node.responses[-1].strip() or "暂时无法" in node.responses[-1]:
            raise AssertionError(node.responses[-1])
        result["embodiment_2"] = {
            "events": events,
            "resume_suffix": handoff.get("resume_suffix"),
            "display": node.responses[-1][:240],
            "route": json.loads(node.routes[-1]) if node.routes else {},
        }
        result["status"] = "passed"
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        if rclpy.ok():
            node.destroy_node()
            rclpy.shutdown()
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == "__main__":
    main()
