"""Verify long legacy TTS text is routed through the streaming queue."""

import json
import time
from pathlib import Path

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.tts_node import TTSNode


def main():
    rclpy.init(args=["--ros-args", "-p", "stream_enabled:=true"])
    tts = TTSNode()
    observer = Node("tts_full_text_probe")
    done = []
    observer.create_subscription(String, "/tts_playback_done", lambda msg: done.append(msg.data), 10)
    publisher = observer.create_publisher(String, "/tts_text_input", 10)
    executor = SingleThreadedExecutor()
    executor.add_node(tts)
    executor.add_node(observer)
    text = "健康提醒，请及时复测并咨询医生。" * 6
    try:
        started = time.monotonic()
        while time.monotonic() - started < 1.0:
            executor.spin_once(timeout_sec=0.1)
        publisher.publish(String(data=text))
        deadline = time.monotonic() + 45
        while not done and time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.2)
        result = {
            "device": "192.168.0.100", "test": "long legacy TTS topic through streaming queue",
            "input_chars": len(text), "done": done, "produced": tts._pcm_relay.produced,
            "consumed": tts._pcm_relay.consumed,
            "scope": "One synthetic long health message; no loudspeaker SPL measurement",
        }
        result["passed"] = done == ["done"] and tts._pcm_relay.produced == tts._pcm_relay.consumed == 1
        Path(__file__).with_name("jetson_tts_full_text_result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
        if not result["passed"]:
            raise SystemExit(1)
    finally:
        executor.remove_node(observer)
        executor.remove_node(tts)
        observer.destroy_node()
        tts.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
