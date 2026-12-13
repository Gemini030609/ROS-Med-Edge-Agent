"""Exercise two queued TTS sentences through the staged ROS node."""

import json
import time

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.tts_node import TTSNode


def main():
    rclpy.init(args=["--ros-args", "-p", "stream_enabled:=true"])
    tts = TTSNode()
    observer = Node("tts_stream_smoke")
    done = []
    observer.create_subscription(String, "/tts_playback_done", lambda msg: done.append(msg.data), 10)
    publisher = observer.create_publisher(String, "/tts_sentence_input", 10)
    executor = SingleThreadedExecutor()
    executor.add_node(tts)
    executor.add_node(observer)
    try:
        started = time.monotonic()
        while time.monotonic() - started < 1.0:
            executor.spin_once(timeout_sec=0.1)
        for value in ("你好，请保持光线充足。", "你好，请保持光线充足。", "__STREAM_END__"):
            publisher.publish(String(data=value))
        deadline = time.monotonic() + 40
        while not done and time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.2)
        result = {
            "done_count": len(done),
            "done_message": done[0] if done else None,
            "produced": tts._pcm_relay.produced,
            "consumed": tts._pcm_relay.consumed,
            "piper_loaded": tts._piper_voice is not None,
            "alsa_open": bool(tts._alsa_mmap and tts._alsa_mmap.is_open()),
            "portaudio_open": bool(tts._playback and tts._playback.is_open()),
            "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
        }
        print(json.dumps(result))
        if result["done_count"] != 1 or result["done_message"] != "done" or result["produced"] != 2 or result["consumed"] != 2:
            raise RuntimeError("TTS queue lost or duplicated a sentence")
    finally:
        executor.remove_node(observer)
        executor.remove_node(tts)
        observer.destroy_node()
        tts.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
