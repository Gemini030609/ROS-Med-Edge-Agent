"""Exercise the ROS skin analysis path with a public nonclinical portrait crop."""

import json
import os
from pathlib import Path
import re
import tempfile
import time

import rclpy
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.vision_bridge_node import VisionBridgeNode


def main():
    image_path = Path(__file__).with_name("skin_positive_public_demo.jpg")
    with tempfile.TemporaryDirectory(prefix="med-agent-skin-positive-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=[
            "--ros-args", "-p", "llm_host:=http://127.0.0.1:19099",
            "-p", "llm_timeout:=90.0", "-p", "max_tokens:=320",
            "-p", "listen_asr:=false",
        ])
        vision = VisionBridgeNode()
        observer = Node("skin_positive_observer")
        seen = {"analysis": [], "done": [], "speech": []}
        observer.create_subscription(
            String, "/vision_analysis_result",
            lambda msg: seen["analysis"].append(json.loads(msg.data)), 10)
        observer.create_subscription(
            String, "/task_done", lambda msg: seen["done"].append(msg.data), 10)
        observer.create_subscription(
            String, "/tts_text_input", lambda msg: seen["speech"].append(msg.data), 10)
        request_pub = observer.create_publisher(String, "/capture_request", 10)
        result_pub = observer.create_publisher(String, "/capture_result", 10)
        raw_response = {"text": ""}
        call_llm = vision._call_llm

        def capture_response(request):
            response = call_llm(request)
            raw_response["text"] = response or ""
            return response

        vision._call_llm = capture_response
        executor = MultiThreadedExecutor(num_threads=2)
        executor.add_node(vision)
        executor.add_node(observer)
        try:
            started = time.monotonic()
            for _ in range(10):
                executor.spin_once(timeout_sec=0.1)
            request_pub.publish(String(data=json.dumps({
                "action": "capture", "body_part": "面部",
                "user_query": "请客观描述画面中的皮肤，不要诊断。",
            }, ensure_ascii=False)))
            for _ in range(5):
                executor.spin_once(timeout_sec=0.1)
            result_pub.publish(String(data=json.dumps({
                "status": "ok", "path": str(image_path),
                "body_part": "面部", "user_query": "请客观描述画面中的皮肤，不要诊断。",
            }, ensure_ascii=False)))
            deadline = time.monotonic() + 95
            while time.monotonic() < deadline and not seen["done"]:
                executor.spin_once(timeout_sec=0.2)
            analyzed = seen["analysis"][-1] if seen["analysis"] else {}
            suitability = re.search(
                r"\[[•●]\s*图像适用性\]\s*(适用|不适用)", raw_response["text"])
            record_id = analyzed.get("record_id")
            stored = vision.store.search(body_part="面部", days=1, limit=5)
            result = {
                "device": "192.168.0.100",
                "test": "ROS positive skin analysis with public portrait crop and real MedGemma",
                "image_source": "Matplotlib sample_data/grace_hopper.jpg, face crop; nonclinical portrait",
                "image_path": image_path.name,
                "model_suitability": suitability.group(1) if suitability else None,
                "model_response_excerpt": raw_response["text"][:800],
                "analysis_status": analyzed.get("status"),
                "image_usable": analyzed.get("image_usable"),
                "risk_level": analyzed.get("risk_level"),
                "risk_flags": analyzed.get("risk_flags"),
                "trend": analyzed.get("trend"),
                "record_id": record_id,
                "stored_record_count": len(stored),
                "speech_received": bool(seen["speech"]),
                "task_done": bool(seen["done"]),
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                "scope": "File-injected public portrait, not CSI capture or clinical skin-risk validation",
            }
            output = Path(__file__).with_name("jetson_skin_positive_result.json")
            output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("SKIN_POSITIVE_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not (result["model_suitability"] == "适用"
                    and result["analysis_status"] == "ok"
                    and result["image_usable"] is True
                    and result["risk_level"] == "low"
                    and result["trend"] == "暂无历史皮肤记录，不能判断变化趋势。"
                    and isinstance(record_id, int)
                    and result["stored_record_count"] == 1
                    and result["speech_received"] and result["task_done"]):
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
