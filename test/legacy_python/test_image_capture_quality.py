"""Capture quality gate prevents dark frames reaching the vision model."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np
import rclpy
from std_msgs.msg import String, UInt8MultiArray

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))
from med_agent.image_capture_node import ImageCaptureNode


class FakeCamera:
    def __init__(self, frame):
        self.frame = frame

    def read(self):
        return True, self.frame.copy()

    def release(self):
        pass


class ImageCaptureQualityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rclpy.init()

    @classmethod
    def tearDownClass(cls):
        rclpy.try_shutdown()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.node = ImageCaptureNode()
        self.node.output_dir = self.temp.name
        self.node._result_pub.publish = Mock()
        self.node._tts_pub.publish = Mock()

    def tearDown(self):
        self.node.destroy_node()
        self.temp.cleanup()

    def capture(self, frame):
        with patch.object(self.node, "_open_camera", return_value=FakeCamera(frame)), \
             patch("med_agent.image_capture_node.time.sleep"):
            self.node.on_capture_request(String(data=json.dumps({
                "body_part": "face", "count": 2,
            })))
        return json.loads(self.node._result_pub.publish.call_args.args[0].data)

    def test_dark_frame_is_rejected_without_writing_image(self):
        frame = np.full((120, 160, 3), 2, dtype=np.uint8)
        result = self.capture(frame)
        self.assertEqual(result["status"], "error")
        self.assertIn("过暗", result["message"])
        self.assertEqual(list(Path(self.temp.name).glob("*.jpg")), [])

    def test_lit_frame_is_saved_with_quality_metrics(self):
        frame = np.full((120, 160, 3), 125, dtype=np.uint8)
        frame[::2, ::2] = 155
        result = self.capture(frame)
        self.assertEqual(result["status"], "ok")
        self.assertGreaterEqual(result["brightness_score"], 25)
        self.assertLessEqual(result["dark_fraction"], 0.9)
        self.assertTrue(Path(result["path"]).is_file())

    def test_featureless_lit_frame_is_rejected(self):
        frame = np.full((120, 160, 3), 125, dtype=np.uint8)
        result = self.capture(frame)
        self.assertEqual(result["status"], "error")
        self.assertIn("模糊", result["message"])

    def test_preview_returns_frame_without_saving_or_analyzing(self):
        frame = np.full((120, 160, 3), 125, dtype=np.uint8)
        frame[::2, ::2] = 155
        self.node._preview_pub.publish = Mock()
        with patch.object(self.node, "_open_camera", return_value=FakeCamera(frame)), \
             patch("med_agent.image_capture_node.time.sleep"):
            self.node.on_capture_request(String(data=json.dumps({
                "action": "preview", "body_part": "面部",
            })))
        result = json.loads(self.node._preview_pub.publish.call_args.args[0].data)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["usable"])
        self.assertTrue(result["image"])
        self.assertEqual(list(Path(self.temp.name).glob("*.jpg")), [])
        self.node._result_pub.publish.assert_not_called()

    def test_shared_camera_frame_decodes_without_opening_device(self):
        frame = np.array([[[10, 20, 30, 255], [40, 50, 60, 255]]], dtype=np.uint8)
        self.node._on_camera_info(String(data=json.dumps({
            "width": 2, "height": 1, "stride": 8,
        })))
        self.node._on_camera_frame(UInt8MultiArray(data=frame.flatten().tolist()))
        with patch.object(self.node, "_open_camera") as camera:
            decoded = self.node._shared_frame()
            camera.assert_not_called()
        self.assertEqual(decoded.shape, (1, 2, 3))
        self.assertEqual(decoded[0, 0].tolist(), [10, 20, 30])


if __name__ == "__main__":
    unittest.main()
