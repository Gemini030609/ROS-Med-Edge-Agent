"""Capture one real CSI camera frame through ImageCaptureNode on Jetson."""

import json
import os
import time

import cv2
import rclpy
from std_msgs.msg import String

from image_capture_node import ImageCaptureNode


def main():
    output_dir = "/tmp/med-agent-image-smoke/captures"
    rclpy.init(args=["--ros-args", "-p", f"output_dir:={output_dir}"])
    node = ImageCaptureNode()
    results = []
    node.create_subscription(String, "/capture_result", lambda msg: results.append(json.loads(msg.data)), 10)
    pub = node.create_publisher(String, "/capture_request", 10)
    try:
        started = time.monotonic()
        while time.monotonic() - started < 2:
            rclpy.spin_once(node, timeout_sec=0.1)
        pub.publish(String(data=json.dumps({"body_part": "test", "count": 1})))
        while not results and time.monotonic() - started < 40:
            rclpy.spin_once(node, timeout_sec=0.2)
        if not results:
            raise RuntimeError("No /capture_result within 40 seconds")
        result = results[0]
        if result.get("status") != "ok":
            raise RuntimeError(f"Camera node failed: {result}")
        path = result["path"]
        frame = cv2.imread(path)
        if frame is None or frame.size == 0:
            raise RuntimeError("Captured JPEG is empty")
        summary = {
            "status": result["status"],
            "shape": list(frame.shape),
            "pixel_std": round(float(frame.std()), 2),
            "sharpness_score": result["sharpness_score"],
            "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
        }
        print(json.dumps(summary))
        os.unlink(path)
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
