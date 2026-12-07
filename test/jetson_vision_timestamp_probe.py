"""Verify capture-time propagation and delayed visual-event clustering on ROS."""

import json
import os
from pathlib import Path
import tempfile
import threading
import time
from datetime import datetime
from types import SimpleNamespace

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.health_runtime_node import HealthRuntimeNode
from med_agent.vision_bridge_node import VisionBridgeNode, _capture_timestamp_iso


class Publisher:
    def __init__(self):
        self.messages = []
        self.ready = threading.Event()

    def publish(self, message):
        self.messages.append(message.data)
        self.ready.set()


def main():
    captured_ts = time.time() - 600
    stamp = _capture_timestamp_iso(captured_ts)
    records = []
    analysis, done = Publisher(), Publisher()
    logger = SimpleNamespace(info=lambda *_: None, error=lambda *_: None)
    fake = SimpleNamespace(
        _pending_capture=None, history_days=30, history_k=3,
        store=SimpleNamespace(search=lambda **_: [],
                              store=lambda record: records.append(record) or 1),
        get_logger=lambda: logger,
        _build_request=lambda *_: {},
        _call_llm=lambda _: "[• 图像适用性]\n适用\n[• 当前观察]\n可见皮肤。",
        _analysis_pub=analysis, _tts_pub=Publisher(), _task_done_pub=done,
    )
    VisionBridgeNode.on_capture_result(fake, String(data=json.dumps({
        "status": "ok", "path": "/test-only-no-image-read.jpg",
        "body_part": "面部", "timestamp": captured_ts,
    })))
    if not done.ready.wait(5):
        raise RuntimeError("vision callback did not finish")
    visual = json.loads(analysis.messages[-1])
    assert records[0]["timestamp"] == visual["timestamp"] == stamp
    assert abs(datetime.fromisoformat(stamp).timestamp() - captured_ts) < .001

    with tempfile.TemporaryDirectory(prefix="med-agent-vision-time-") as runtime:
        os.environ["ROS_HOME"] = runtime
        rclpy.init()
        node = HealthRuntimeNode()
        observer = Node("vision_timestamp_observer")
        executor = SingleThreadedExecutor()
        executor.add_node(node)
        executor.add_node(observer)
        received = []
        observer.create_subscription(String, "/health_event_timeline",
                                     lambda m: received.append(json.loads(m.data)), 10)
        event_pub = observer.create_publisher(String, "/health_event_input", 10)
        image_pub = observer.create_publisher(String, "/vision_analysis_result", 10)
        try:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                executor.spin_once(timeout_sec=.1)
            event_pub.publish(String(data=json.dumps({
                "modality": "vital", "local_ts": captured_ts,
                "timestamp_unit": "s", "payload": {"sbp": 120},
            })))
            image_pub.publish(String(data=json.dumps(visual)))
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                executor.spin_once(timeout_sec=.1)
                if len(node._events) == 2 and received and sum(
                        len(e["members"]) for e in received[-1]["events"]) == 2:
                    break
            latest = received[-1] if received else {}
            image = next(e for e in node._events if e.modality == "image")
            result = {
                "test": "capture timestamp survives visual analysis and ROS timeline",
                "device": "192.168.0.100", "simulated_analysis_delay_seconds": 600,
                "stored_timestamp_matches_capture": records[0]["timestamp"] == stamp,
                "analysis_timestamp_matches_capture": visual["timestamp"] == stamp,
                "image_corrected_error_ms": abs(image.corrected_ts - captured_ts * 1000),
                "cluster_count": latest.get("count"),
                "modalities": latest.get("context_packet", {}).get("modalities"),
                "scope": "Synthetic capture timestamp and injected model response; real ROS transport and clustering, no camera or model accuracy measurement",
            }
            result["passed"] = (result["image_corrected_error_ms"] < 1
                                and result["cluster_count"] == 1
                                and result["modalities"] == ["image", "vital"])
            Path(__file__).with_name("jetson_vision_timestamp_result.json").write_text(
                json.dumps(result, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(result))
            assert result["passed"], result
        finally:
            for item in (node, observer):
                executor.remove_node(item)
                item.destroy_node()
            executor.shutdown()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
