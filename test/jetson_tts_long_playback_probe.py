"""Verify a long synthesized TTS turn reaches playback completion on Jetson."""

import argparse
import json
import time

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.tts_node import TTSNode


SENTENCE = "请保持规律作息，适量运动，注意饮食均衡。如有持续不适，请及时咨询医生。"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=150.0)
    args = parser.parse_args()

    rclpy.init(args=["--ros-args", "-p", "stream_enabled:=true"])
    tts = TTSNode()
    observer = Node("tts_long_playback_probe")
    done = []
    plays = []
    observer.create_subscription(
        String, "/tts_playback_done", lambda msg: done.append(msg.data), 10)
    publisher = observer.create_publisher(String, "/tts_sentence_input", 10)
    original_play = tts._play_pcm_with_paplay

    def measure_play(pcm, sample_rate):
        started = time.monotonic()
        succeeded = original_play(pcm, sample_rate)
        plays.append({
            "pcm_seconds": round(len(pcm) / sample_rate, 2),
            "paplay_seconds": round(time.monotonic() - started, 2),
            "paplay_succeeded": succeeded,
        })
        return succeeded

    tts._play_pcm_with_paplay = measure_play
    executor = SingleThreadedExecutor()
    executor.add_node(tts)
    executor.add_node(observer)
    try:
        started = time.monotonic()
        while time.monotonic() - started < 1.0:
            executor.spin_once(timeout_sec=0.1)
        publisher.publish(String(data=SENTENCE * args.repeat))
        publisher.publish(String(data="__STREAM_END__"))
        deadline = time.monotonic() + args.timeout
        while not done and time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.2)
        result = {
            "done": done,
            "paplay_available": bool(tts._paplay),
            "plays": plays,
            "produced": tts._pcm_relay.produced,
            "consumed": tts._pcm_relay.consumed,
            "elapsed_seconds": round(time.monotonic() - started, 2),
        }
        print("TTS_LONG_PLAYBACK=" + json.dumps(result, ensure_ascii=False))
        if (done != ["done"] or len(plays) != 1
                or not plays[0]["paplay_succeeded"]
                or plays[0]["pcm_seconds"] <= 20):
            raise SystemExit(1)
    finally:
        executor.remove_node(observer)
        executor.remove_node(tts)
        observer.destroy_node()
        tts.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
