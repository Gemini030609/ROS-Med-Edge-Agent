"""Verify a spoken time expression through the ROS reminder path on Jetson."""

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


PROMPT = "提醒我晚上8点半喝水"


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-reminder-time-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=[
            "--ros-args", "-p", "rag_enabled:=false",
            "-p", "long_memory_enabled:=false",
            "-p", "power_l2_enabled:=false",
        ])
        agent = AgentNode()
        observer = Node("reminder_time_observer")
        responses = []
        done = []
        observer.create_subscription(
            String, "/text_response", lambda msg: responses.append(msg.data), 10)
        observer.create_subscription(
            String, "/task_done", lambda msg: done.append(msg.data), 10)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        executor = SingleThreadedExecutor()
        executor.add_node(agent)
        executor.add_node(observer)
        try:
            for _ in range(10):
                executor.spin_once(timeout_sec=0.1)
            publisher.publish(String(data=PROMPT))
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not done:
                executor.spin_once(timeout_sec=0.1)
            scheduled = agent.agent._task_queue
            result = {
                "device": "192.168.0.100",
                "prompt": PROMPT,
                "response": responses[-1] if responses else "",
                "scheduled": scheduled,
                "task_done": done,
            }
            result["passed"] = (
                "20:30" in result["response"]
                and len(scheduled) == 1
                and scheduled[0]["time"] == "20:30"
                and done == ["done"]
            )
            Path(__file__).with_name("jetson_reminder_time_ros_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print("REMINDER_TIME_ROS_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not result["passed"]:
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(agent)
            observer.destroy_node()
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
