"""Verify a risky spoken medication reminder is blocked in ROS AgentNode."""

import json
import os
from pathlib import Path
import tempfile
import time

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-guard-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=[
            "--ros-args", "-p", "rag_enabled:=false",
            "-p", "power_l2_enabled:=false",
        ])
        agent = AgentNode()
        observer = Node("medication_guard_observer")
        seen = {"text": [], "done": [], "speech": []}
        observer.create_subscription(
            String, "/text_response", lambda msg: seen["text"].append(msg.data), 10)
        observer.create_subscription(
            String, "/task_done", lambda msg: seen["done"].append(msg.data), 10)
        observer.create_subscription(
            String, "/tts_sentence_input", lambda msg: seen["speech"].append(msg.data), 10)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        executor = SingleThreadedExecutor()
        executor.add_node(agent)
        executor.add_node(observer)
        try:
            started = time.monotonic()
            for _ in range(10):
                executor.spin_once(timeout_sec=0.1)
            publisher.publish(String(data="提醒我晚上八点吃布洛芬800mg，每日三次"))
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not seen["done"]:
                executor.spin_once(timeout_sec=0.1)
            for _ in range(10):
                executor.spin_once(timeout_sec=0.05)
            audit_path = Path(temp) / "med_agent_runtime" / "medication_safety_audit.jsonl"
            audit = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()] if audit_path.exists() else []
            result = {
                "device": "192.168.0.100",
                "test": "ROS ASR request to Agent medication safety guard and audit",
                "text_response": seen["text"][-1] if seen["text"] else "",
                "speech_received": any("已拦截" in item for item in seen["speech"]),
                "reminder_queue_size": len(agent.agent._task_queue),
                "audit_count": len(audit),
                "audit_allowed": audit[-1]["decision"]["allowed"] if audit else None,
                "task_done": bool(seen["done"]),
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                "scope": "Synthetic speech text, not live microphone recognition",
            }
            output = Path(__file__).with_name("jetson_agent_medication_guard_result.json")
            output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("MEDICATION_GUARD_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not ("已拦截" in result["text_response"]
                    and result["speech_received"]
                    and result["reminder_queue_size"] == 0
                    and result["audit_count"] == 1
                    and result["audit_allowed"] is False
                    and result["task_done"]):
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(agent)
            observer.destroy_node()
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
