"""Verify missing lactation rules block a ROS medication reminder."""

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
    with tempfile.TemporaryDirectory(prefix="med-agent-lactation-") as temp:
        os.environ["ROS_HOME"] = temp
        runtime = Path(temp) / "med_agent_runtime"
        profile_dir = runtime / "long_memory" / "profiles"
        profile_dir.mkdir(parents=True)
        (profile_dir / "user_profile.json").write_text(json.dumps({
            "breastfeeding": True, "pregnant": False, "allergies": [],
            "health_conditions": [],
        }, ensure_ascii=False), encoding="utf-8")

        rclpy.init(args=["--ros-args", "-p", "rag_enabled:=false",
                         "-p", "power_l2_enabled:=false",
                         "-p", "long_memory_enabled:=true"])
        agent = AgentNode()
        observer = Node("special_population_observer")
        seen = {"text": [], "speech": [], "done": []}
        observer.create_subscription(
            String, "/text_response", lambda msg: seen["text"].append(msg.data), 10)
        observer.create_subscription(
            String, "/tts_sentence_input", lambda msg: seen["speech"].append(msg.data), 10)
        observer.create_subscription(
            String, "/task_done", lambda msg: seen["done"].append(msg.data), 10)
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
            for _ in range(10):
                executor.spin_once(timeout_sec=0.05)

            audit_file = runtime / "medication_safety_audit.jsonl"
            audit = (
                [json.loads(line) for line in
                 audit_file.read_text(encoding="utf-8").splitlines()]
                if audit_file.exists() else []
            )
            violations = [item["rule"] for item in
                          audit[-1]["decision"]["violations"]] if audit else []
            result = {
                "device": "192.168.0.100",
                "test": "ROS synthetic lactation profile with missing drug-specific rule",
                "profile_loaded": agent.long_memory._load_profile().get("breastfeeding"),
                "response": seen["text"][-1] if seen["text"] else "",
                "spoken": seen["speech"],
                "task_done": bool(seen["done"]),
                "reminder_queue_size": len(agent.agent._task_queue),
                "audit_count": len(audit),
                "audit_allowed": audit[-1]["decision"]["allowed"] if audit else None,
                "violations": violations,
                "scope": "Synthetic local profile and ROS text; not a drug-specific clinical judgment",
            }
            result["passed"] = (
                result["profile_loaded"] is True
                and result["task_done"]
                and result["reminder_queue_size"] == 0
                and result["audit_count"] == 1
                and result["audit_allowed"] is False
                and "breastfeeding_rule_unavailable" in violations
                and "哺乳期用药规则" in result["response"]
                and any("哺乳期用药规则" in text for text in seen["speech"])
                and len(seen["speech"][0]) < len(result["response"])
            )
            Path(__file__).with_name(
                "jetson_medication_special_population_result.json").write_text(
                    json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
            print("SPECIAL_POPULATION_RESULT=" + json.dumps(result, ensure_ascii=True))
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
