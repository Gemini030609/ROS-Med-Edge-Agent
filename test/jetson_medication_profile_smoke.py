"""Verify installed AgentNode uses the local patient profile for safety."""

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
    with tempfile.TemporaryDirectory(prefix="med-agent-profile-") as temp:
        os.environ["ROS_HOME"] = temp
        profile_dir = Path(temp) / "med_agent_runtime" / "long_memory" / "profiles"
        profile_dir.mkdir(parents=True)
        (profile_dir / "user_profile.json").write_text(json.dumps({
            "age": 66, "renal_function": "肾功能不全", "allergies": [],
            "health_conditions": [], "pregnant": False, "breastfeeding": False,
        }, ensure_ascii=False), encoding="utf-8")
        rclpy.init(args=["--ros-args", "-p", "rag_enabled:=false",
                         "-p", "power_l2_enabled:=false", "-p", "long_memory_enabled:=true"])
        agent = AgentNode()
        observer = Node("medication_profile_observer")
        seen = {"text": [], "done": []}
        observer.create_subscription(String, "/text_response", lambda m: seen["text"].append(m.data), 10)
        observer.create_subscription(String, "/task_done", lambda m: seen["done"].append(m.data), 10)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        executor = SingleThreadedExecutor()
        executor.add_node(agent)
        executor.add_node(observer)
        try:
            for _ in range(10):
                executor.spin_once(timeout_sec=0.1)
            publisher.publish(String(data="提醒我晚上八点吃布洛芬200mg"))
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not seen["done"]:
                executor.spin_once(timeout_sec=0.1)
            result = {
                "device": "192.168.0.100",
                "test": "ROS medication reminder with synthetic local profile",
                "profile_loaded": agent.long_memory is not None,
                "task_done": bool(seen["done"]),
                "reminder_queue_size": len(agent.agent._task_queue),
                "contraindication_spoken": any("肾功能不全" in text for text in seen["text"]),
                "active_medications_after_rejection": agent.long_memory._load_medications_state()["active"],
                "followup_tasks_after_rejection": agent.long_memory.list_tasks(include_done=False),
                "scope": "Synthetic profile and ASR text; no patient record or microphone input",
            }
            Path(__file__).with_name("jetson_medication_profile_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("MEDICATION_PROFILE_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not (result["profile_loaded"] and result["task_done"]
                    and result["reminder_queue_size"] == 0
                    and result["contraindication_spoken"]
                    and not result["active_medications_after_rejection"]
                    and not result["followup_tasks_after_rejection"]):
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(agent)
            observer.destroy_node()
            agent.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
