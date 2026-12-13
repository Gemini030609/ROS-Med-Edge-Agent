#!/usr/bin/env python3
"""CSI camera capture node for skin monitoring.

Subscribes to /capture_request, captures photos via GStreamer,
evaluates sharpness, and publishes results to /capture_result.

Usage:
    ros2 run med_agent image_capture_node
"""

import json
import base64
import os
import sys
import time
import threading
from uuid import uuid4

# Use system OpenCV (NVIDIA JetPack version with GStreamer CSI support)
# Must be done before any cv2 import in the venv
sys.path.insert(0, '/usr/lib/python3/dist-packages')

import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from std_msgs.msg import String
from std_msgs.msg import UInt8MultiArray
from rclpy.qos import QoSProfile, ReliabilityPolicy, HistoryPolicy
import numpy as np


class ImageCaptureNode(Node):
    def __init__(self):
        super().__init__("image_capture_node")

        self.declare_parameter("camera_device", 0)
        self.declare_parameter("capture_width", 1280)
        self.declare_parameter("capture_height", 720)
        self.declare_parameter("capture_count", 3)
        self.declare_parameter("jpeg_quality", 85)
        self.declare_parameter("output_dir", "/tmp/skin_captures")
        self.declare_parameter("min_brightness", 25.0)
        self.declare_parameter("max_dark_fraction", 0.9)
        self.declare_parameter("min_sharpness", 10.0)

        self.device = self.get_parameter("camera_device").value
        self.width = self.get_parameter("capture_width").value
        self.height = self.get_parameter("capture_height").value
        self.count = self.get_parameter("capture_count").value
        self.jpeg_quality = self.get_parameter("jpeg_quality").value
        self.output_dir = self.get_parameter("output_dir").value
        self.min_brightness = float(self.get_parameter("min_brightness").value)
        self.max_dark_fraction = float(self.get_parameter("max_dark_fraction").value)
        self.min_sharpness = float(self.get_parameter("min_sharpness").value)
        self.cap = None
        self._frame_lock = threading.Lock()
        self._shared_frame_data = None
        self._shared_frame_time = 0.0
        self._shared_info = {}

        os.makedirs(self.output_dir, exist_ok=True)

        self._sub = self.create_subscription(String, "/capture_request", self.on_capture_request, 10)
        self._camera_info_sub = self.create_subscription(
            String, "/camera/image_info", self._on_camera_info, 2)
        self._camera_frame_sub = self.create_subscription(
            UInt8MultiArray, "/camera/image_raw", self._on_camera_frame,
            QoSProfile(history=HistoryPolicy.KEEP_LAST, depth=1,
                       reliability=ReliabilityPolicy.BEST_EFFORT))
        self._result_pub = self.create_publisher(String, "/capture_result", 10)
        self._preview_pub = self.create_publisher(String, "/capture_preview", 10)
        self._tts_pub = self.create_publisher(String, "/tts_text_input", 10)

        self.get_logger().info(f"ImageCaptureNode ready: {self.width}x{self.height}")

    def _open_camera(self):
        import cv2

        # Try CSI (nvarguscamerasrc) first, fallback to V4L2
        gst_pipeline = (
            f"nvarguscamerasrc sensor-id={self.device} ! "
            "video/x-raw(memory:NVMM),width={w},height={h},format=NV12 ! "
            "nvvidconv ! video/x-raw,format=BGRx ! "
            "videoconvert ! video/x-raw,format=BGR ! appsink drop=1"
        ).format(w=self.width, h=self.height)

        cap = cv2.VideoCapture(gst_pipeline, cv2.CAP_GSTREAMER)
        if not cap.isOpened():
            cap.release()
            self.get_logger().warn("CSI camera failed, trying V4L2 fallback...")
            cap = cv2.VideoCapture(self.device)
            if not cap.isOpened():
                cap.release()
                self.get_logger().error("No camera available")
                return None
            self.get_logger().info("Using V4L2 camera")
        else:
            self.get_logger().info("Using CSI camera (nvarguscamerasrc)")
        return cap

    def _on_camera_info(self, msg):
        try:
            info = json.loads(msg.data)
            if int(info.get("width", 0)) > 0 and int(info.get("height", 0)) > 0:
                with self._frame_lock:
                    self._shared_info = info
        except (ValueError, TypeError):
            pass

    def _on_camera_frame(self, msg):
        with self._frame_lock:
            self._shared_frame_data = bytes(msg.data)
            self._shared_frame_time = time.monotonic()

    def _shared_frame(self):
        """Decode the latest frame from the already running C++ CSI owner."""
        import cv2
        with self._frame_lock:
            if (self._shared_frame_data is None
                    or time.monotonic() - self._shared_frame_time > 2.0):
                return None
            raw = self._shared_frame_data
            info = dict(self._shared_info)
        width = int(info.get("width", 0) or 0)
        height = int(info.get("height", 0) or 0)
        stride = int(info.get("stride", width * 4) or 0)
        if width <= 0 or height <= 0 or stride < width * 4 or len(raw) < height * stride:
            return None
        pixels = np.frombuffer(raw, dtype=np.uint8, count=height * stride)
        bgra = pixels.reshape(height, stride)[:, :width * 4].reshape(height, width, 4)
        return cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)

    def on_capture_request(self, msg):
        try:
            req = json.loads(msg.data)
        except json.JSONDecodeError:
            req = {"action": "capture", "body_part": "未知", "count": self.count}
        if not isinstance(req, dict):
            req = {}

        body_part = str(req.get("body_part", "未知"))[:40]
        if req.get("action") == "preview":
            self._publish_preview(body_part)
            return
        try:
            count = max(1, min(int(req.get("count", self.count)), 5))
        except (TypeError, ValueError):
            count = self.count
        user_query = str(req.get("user_query", ""))

        self.get_logger().info(f"Capture request: part={body_part}, count={count}")

        # TTS guidance
        self._tts_pub.publish(String(
            data=f"好的，请把{body_part}靠近摄像头，保持光线充足，不要移动..."))

        # Re-open camera fresh each time (CSI pipeline degrades if left idle)
        import cv2
        frames = []
        shared = self._shared_frame()
        if shared is not None:
            candidates = [shared]
        else:
            if self.get_publishers_info_by_topic("/camera/image_raw"):
                self._publish_error("摄像头画面尚未就绪，请稍后重试")
                return
            cap = self._open_camera()
            if cap is None:
                self._publish_error("摄像头未能打开，请重试")
                return
            try:
                for _ in range(10):
                    cap.read()
                    time.sleep(0.05)
                candidates = []
                for _ in range(count):
                    ret, frame = cap.read()
                    if ret and frame is not None and frame.size > 0:
                        candidates.append(frame)
                    time.sleep(0.1)
            finally:
                cap.release()

        for i, frame in enumerate(candidates):
            if frame is not None and frame.size > 0:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                sharpness = cv2.Laplacian(gray, cv2.CV_64F).var()
                brightness = float(gray.mean())
                dark_fraction = float((gray < 25).mean())
                if sharpness < 1.0 and i < len(candidates) - 1:
                    continue
                frames.append((frame, sharpness, brightness, dark_fraction))
                self.get_logger().info(
                    f"Frame {i+1}/{count} sharpness={sharpness:.1f} "
                    f"brightness={brightness:.1f} dark={dark_fraction:.2f}")

        if not frames:
            self._publish_error("拍照失败，请调整光线后重试")
            return

        usable = [item for item in frames
                  if item[2] >= self.min_brightness
                  and item[3] <= self.max_dark_fraction
                  and item[1] >= self.min_sharpness]
        if not usable:
            if all(item[2] < self.min_brightness or
                   item[3] > self.max_dark_fraction for item in frames):
                self._publish_error("画面过暗，请增加光线并重新拍照")
            else:
                self._publish_error("画面模糊，请保持设备稳定并重新拍照")
            return
        best_frame, best_score, brightness, dark_fraction = max(
            usable, key=lambda x: x[1])

        ts = int(time.time())
        filename = f"skin_{ts}_{uuid4().hex[:8]}.jpg"
        filepath = os.path.join(self.output_dir, filename)
        if not cv2.imwrite(filepath, best_frame, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality]):
            self._publish_error("照片保存失败，请重试")
            return

        result = {
            "path": filepath,
            "timestamp": ts,
            "body_part": body_part,
            "user_query": user_query,
            "sharpness_score": round(best_score, 1),
            "brightness_score": round(brightness, 1),
            "dark_fraction": round(dark_fraction, 3),
            "width": self.width,
            "height": self.height,
            "status": "ok",
        }
        self._result_pub.publish(String(data=json.dumps(result, ensure_ascii=False)))
        self.get_logger().info(
            f"Capture done: {filepath} (sharpness={best_score:.1f})"
        )

    def _publish_preview(self, body_part):
        """Return one temporary camera frame for user confirmation, without analysis."""
        import cv2
        frame = self._shared_frame()
        cap = None
        if frame is None:
            if self.get_publishers_info_by_topic("/camera/image_raw"):
                self._preview_pub.publish(String(data=json.dumps({
                    "status": "error", "message": "摄像头画面尚未就绪，请稍后重试"},
                    ensure_ascii=False)))
                return
            cap = self._open_camera()
            if cap is None:
                self._preview_pub.publish(String(data=json.dumps({
                    "status": "error", "message": "摄像头未能打开，请重试"},
                    ensure_ascii=False)))
                return
        try:
            if cap is not None:
                for _ in range(10):
                    ok, candidate = cap.read()
                    if ok and candidate is not None and candidate.size > 0:
                        frame = candidate
                    time.sleep(0.05)
            if frame is None:
                raise RuntimeError("未取得画面，请检查摄像头")
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            brightness = float(gray.mean())
            dark_fraction = float((gray < 25).mean())
            usable = (sharpness >= self.min_sharpness
                      and brightness >= self.min_brightness
                      and dark_fraction <= self.max_dark_fraction)
            hint = ("画面清晰度和亮度可用，请确认拍摄区域后继续。" if usable
                    else "画面过暗，请增加光线并重拍。" if brightness < self.min_brightness
                    or dark_fraction > self.max_dark_fraction
                    else "画面模糊，请保持设备稳定并重拍。")
            ok, encoded = cv2.imencode('.jpg', frame,
                                       [cv2.IMWRITE_JPEG_QUALITY, 65])
            if not ok:
                raise RuntimeError("预览编码失败，请重试")
            payload = {
                "status": "ok", "body_part": body_part, "usable": usable,
                "hint": hint, "sharpness_score": round(sharpness, 1),
                "brightness_score": round(brightness, 1),
                "dark_fraction": round(dark_fraction, 3),
                "image": base64.b64encode(encoded.tobytes()).decode('ascii'),
            }
        except Exception as exc:
            payload = {"status": "error", "message": str(exc)}
        finally:
            if cap is not None:
                cap.release()
        self._preview_pub.publish(String(data=json.dumps(payload, ensure_ascii=False)))

    def _publish_error(self, message: str):
        self.get_logger().error(message)
        self._result_pub.publish(String(data=json.dumps({"status": "error", "message": message})))
        self._tts_pub.publish(String(data=message))

    def destroy_node(self):
        if self.cap is not None:
            self.cap.release()
        super().destroy_node()


def main(args=None):
    rclpy.init(args=args)
    node = ImageCaptureNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
