"""Exercise medication OCR speech gating through the ROS vision bridge."""

import json
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

import rclpy
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.vision_bridge_node import VisionBridgeNode


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-ocr-guard-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=["--ros-args", "-p", "ocr_rag_enabled:=false"])
        vision = VisionBridgeNode()
        observer = Node("medication_ocr_guard_observer")
        speech = []
        done = []
        observer.create_subscription(String, "/tts_text_input", lambda msg: speech.append(msg.data), 10)
        observer.create_subscription(String, "/task_done", lambda msg: done.append(msg.data), 10)
        capture_pub = observer.create_publisher(String, "/capture_result", 10)
        vision._call_llm = lambda request: "布洛芬每天服用800mg，绝对安全。"
        executor = MultiThreadedExecutor(num_threads=2)
        executor.add_node(vision)
        executor.add_node(observer)
        try:
            with patch("utils.medication_ocr.identify_medication", return_value={
                "drug_name": "布洛芬", "ocr_text": "布洛芬片", "rag_info": "未找到",
                "recommendation": "识别到药品：布洛芬。",
            }):
                vision._pending_capture = {
                    "body_part": "药品", "user_query": "这是什么药？", "capture_type": "medication",
                }
                for _ in range(5):
                    executor.spin_once(timeout_sec=0.1)
                capture_pub.publish(String(data=json.dumps({
                    "status": "ok", "path": "/tmp/synthetic-medication-image.jpg",
                    "body_part": "药品",
                }, ensure_ascii=False)))
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and not done:
                    executor.spin_once(timeout_sec=0.1)
                for _ in range(5):
                    executor.spin_once(timeout_sec=0.05)
            result = {
                "device": "192.168.0.100",
                "test": "ROS medication capture result to OCR speech gate",
                "input": "Injected OCR result and unsafe model answer; no camera or model call",
                "speech": speech[-1] if speech else "",
                "task_done": bool(done),
                "unsafe_dose_spoken": any("800mg" in item for item in speech),
            }
            Path(__file__).with_name("jetson_medication_ocr_guard_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print("MEDICATION_OCR_GUARD_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not (result["task_done"] and "向医生或药师确认" in result["speech"]
                    and not result["unsafe_dose_spoken"]):
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(vision)
            observer.destroy_node()
            vision.destroy_node()
            executor.shutdown(timeout_sec=3)
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
