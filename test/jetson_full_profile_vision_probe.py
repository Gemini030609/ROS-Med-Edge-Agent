"""Probe a public image through an already running full ROS profile."""

import argparse
import json
from pathlib import Path
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    image = Path(__file__).with_name("skin_positive_public_demo.jpg")
    if not image.is_file():
        raise SystemExit(f"Missing public image: {image}")

    rclpy.init()
    node = Node("full_profile_vision_probe")
    seen = {key: [] for key in ("analysis", "done", "speech", "playback")}
    started = None

    def watch(key):
        def callback(message):
            elapsed = None if started is None else round((time.monotonic() - started) * 1000, 2)
            seen[key].append((elapsed, message.data))
        return callback

    for topic, key in (
        ("/vision_analysis_result", "analysis"),
        ("/task_done", "done"),
        ("/tts_text_input", "speech"),
        ("/tts_playback_done", "playback"),
    ):
        node.create_subscription(String, topic, watch(key), 10)
    publisher = node.create_publisher(String, "/capture_result", 10)
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.2)
            if any(info.node_name.lstrip("/") == "vision_bridge_node"
                   for info in node.get_subscriptions_info_by_topic("/capture_result")):
                break
        else:
            raise RuntimeError("VisionBridge subscription not discovered")

        started = time.monotonic()
        publisher.publish(String(data=json.dumps({
            "status": "ok", "path": str(image), "body_part": "面部",
            "user_query": "请客观描述画面中的皮肤，不要诊断。",
            "timestamp": time.time(),
        }, ensure_ascii=False)))
        deadline = started + 110
        while not seen["done"] and time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.2)
        deadline = time.monotonic() + 60
        while not seen["playback"] and time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.2)

        analysis = json.loads(seen["analysis"][-1][1]) if seen["analysis"] else {}
        result = {
            "device": "192.168.0.100",
            "test": "full profile MedGemma image and TTS turn",
            "input": "public nonclinical portrait via /capture_result",
            "analysis_status": analysis.get("status"),
            "image_usable": analysis.get("image_usable"),
            "record_id": analysis.get("record_id"),
            "risk_level": analysis.get("risk_level"),
            "analysis_ms": seen["analysis"][0][0] if seen["analysis"] else None,
            "speech_received": bool(seen["speech"]),
            "task_done": bool(seen["done"]),
            "playback_status": seen["playback"][-1][1] if seen["playback"] else None,
            "playback_done_ms": seen["playback"][-1][0] if seen["playback"] else None,
            "scope": "Public file injection, production full-profile nodes; no camera or clinical accuracy claim",
        }
        result["passed"] = bool(
            result["analysis_status"] == "ok" and result["image_usable"] is True
            and isinstance(result["record_id"], int) and result["speech_received"]
            and result["task_done"] and result["playback_status"] == "done"
        )
        Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("FULL_PROFILE_VISION=" + json.dumps(result, ensure_ascii=True))
        if not result["passed"]:
            raise SystemExit(1)
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
