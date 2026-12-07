"""One real CSI capture and MedGemma multimodal ROS analysis on Jetson."""

import json
import os
import re
import shutil
import tempfile
import time

import rclpy
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.image_capture_node import ImageCaptureNode
from med_agent.vision_bridge_node import VisionBridgeNode


def main():
    router_mode = os.environ.get("MED_AGENT_TEST_ROUTER") == "1"
    result_tag = os.environ.get("VISION_RESULT_TAG", "")
    result_suffix = f"_{result_tag}" if result_tag else ""
    with tempfile.TemporaryDirectory(prefix="med-agent-vision-") as temp:
        os.environ["ROS_HOME"] = temp
        ros_args = [
            "--ros-args", "-p", "capture_width:=640", "-p", "capture_height:=480",
            "-p", "capture_count:=2", "-p", f"output_dir:={temp}",
            "-p", "llm_host:=http://127.0.0.1:19099",
            "-p", "llm_timeout:=90.0", "-p", "max_tokens:=192",
            "-p", "listen_asr:=false",
        ]
        if router_mode:
            ros_args.extend(["-p", "llm_model:=medgemma-vision"])
        rclpy.init(args=ros_args)
        capture = ImageCaptureNode()
        vision = VisionBridgeNode()
        model_response = {"text": ""}
        call_llm = vision._call_llm

        def capture_model_response(request):
            response = call_llm(request)
            model_response["text"] = response or ""
            return response

        vision._call_llm = capture_model_response
        observer = Node("vision_live_observer")
        seen = {"capture": [], "analysis": [], "done": []}
        observer.create_subscription(
            String, "/capture_result", lambda m: seen["capture"].append(json.loads(m.data)), 10)
        observer.create_subscription(
            String, "/vision_analysis_result", lambda m: seen["analysis"].append(json.loads(m.data)), 10)
        observer.create_subscription(
            String, "/task_done", lambda m: seen["done"].append(m.data), 10)
        publisher = observer.create_publisher(String, "/capture_request", 10)
        executor = MultiThreadedExecutor(num_threads=3)
        for node in (capture, vision, observer):
            executor.add_node(node)
        try:
            started = time.monotonic()
            while time.monotonic() - started < 1:
                executor.spin_once(timeout_sec=0.1)
            publisher.publish(String(data=json.dumps({
                "action": "capture", "body_part": "test",
                "user_query": "请先判断画面能否用于皮肤观察；若不是皮肤图像，不要诊断。",
                "count": 2,
            }, ensure_ascii=False)))
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline and not seen["done"]:
                executor.spin_once(timeout_sec=0.2)
            captured = seen["capture"][-1] if seen["capture"] else {}
            analyzed = seen["analysis"][-1] if seen["analysis"] else {}
            if captured.get("status") == "ok":
                shutil.copyfile(
                    captured["path"],
                    os.path.join(
                        os.path.dirname(__file__),
                        f"jetson_live_vision{result_suffix}_capture.jpg",
                    ),
                )
            description = analyzed.get("description", "")
            raw_response = model_response["text"]
            suitability = re.search(
                r"\[[•●]\s*图像适用性\]\s*(适用|不适用)", raw_response)
            result = {
                "test": "live CSI capture and MedGemma ROS skin suitability gate",
                "device": "192.168.0.100",
                "model": "medgemma-1.5-4b-it-Q4_K_S.gguf",
                "model_router": router_mode,
                "scene": "desktop equipment, not skin",
                "capture_status": captured.get("status"),
                "capture_error": captured.get("message"),
                "brightness_score": captured.get("brightness_score"),
                "dark_fraction": captured.get("dark_fraction"),
                "sharpness_score": captured.get("sharpness_score"),
                "analysis_received": bool(analyzed),
                "analysis_status": analyzed.get("status"),
                "model_suitability": suitability.group(1) if suitability else None,
                "model_response_excerpt": raw_response[:400],
                "image_usable": analyzed.get("image_usable"),
                "risk_level": analyzed.get("risk_level"),
                "description_excerpt": description[:300],
                "description_question_marks": description.count("?"),
                "description_cjk_count": len(re.findall(r"[\u4e00-\u9fff]", description)),
                "record_id": analyzed.get("record_id"),
                "task_done": bool(seen["done"]),
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                "scope": "Test scene only; not a clinical image accuracy evaluation",
            }
            result_path = os.path.join(
                os.path.dirname(__file__),
                f"jetson_live_vision{result_suffix}_result.json",
            )
            with open(result_path, "w", encoding="utf-8") as output:
                json.dump(result, output, ensure_ascii=False, indent=2)
                output.write("\n")
            print("VISION_LIVE_RESULT=" + json.dumps(result, ensure_ascii=False))
            if not (result["capture_status"] == "ok" and result["analysis_received"]
                    and result["analysis_status"] == "invalid_image"
                    and result["image_usable"] is False
                    and result["risk_level"] == "unassessed"
                    and result["record_id"] is None):
                raise SystemExit(1)
        finally:
            for node in (observer, vision, capture):
                executor.remove_node(node)
                node.destroy_node()
            executor.shutdown(timeout_sec=3)
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
