"""Measure PCM gain in a real Jetson TTS ROS turn with physical playback path."""

import json
import os
from pathlib import Path
import time
from uuid import uuid4

import numpy as np
import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from rclpy.qos import QoSProfile, DurabilityPolicy
from std_msgs.msg import String

from med_agent.tts_node import TTSNode


def rms(samples):
    data = np.asarray(samples, dtype=np.float64)
    return float(np.sqrt(np.mean(data * data))) if data.size else 0.0


def main():
    original_domain = os.environ.get("ROS_DOMAIN_ID")
    os.environ["ROS_DOMAIN_ID"] = "224"
    rclpy.init(args=["--ros-args", "-p", "stream_enabled:=true"])
    tts = TTSNode()
    observer = Node("tts_volume_probe")
    states = []
    done = []
    gains = []
    observer.create_subscription(
        String, "/tts_volume_state", lambda msg: states.append(msg.data),
        QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
    observer.create_subscription(
        String, "/tts_turn_playback_done", lambda msg: done.append(json.loads(msg.data)), 10)
    control = observer.create_publisher(String, "/tts_volume_control", 10)
    sentence = observer.create_publisher(String, "/tts_sentence_input", 20)
    original_scale = tts._scale_pcm

    def measured_scale(pcm, percent):
        output = original_scale(pcm, percent)
        gains.append({"percent": percent, "input_rms": rms(pcm),
                      "output_rms": rms(output)})
        return output

    tts._scale_pcm = measured_scale
    executor = SingleThreadedExecutor()
    executor.add_node(tts)
    executor.add_node(observer)
    result = {}
    try:
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and states != ["100"]:
            executor.spin_once(timeout_sec=0.1)
        control.publish(String(data="50"))
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and "50" not in states:
            executor.spin_once(timeout_sec=0.1)
        turn_id = uuid4().hex
        sentence.publish(String(data=f"__STREAM_START__:{turn_id}"))
        sentence.publish(String(data="你好，请注意休息。"))
        sentence.publish(String(data=f"__STREAM_END__:{turn_id}"))
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline and not done:
            executor.spin_once(timeout_sec=0.2)
        gain = next((x for x in gains if x["percent"] == 50 and x["input_rms"] > 100), None)
        ratio = gain["output_rms"] / gain["input_rms"] if gain else None
        result = {"device": "192.168.0.100", "volume_states": states,
                  "playback_events": done, "pcm_gain": gain,
                  "measured_rms_ratio": ratio,
                  "playback_backend": "ALSA mmap" if tts._alsa_mmap and tts._alsa_mmap.is_open()
                      else ("PulseAudio paplay" if tts._paplay else "PortAudio"),
                  "scope": "Real Jetson Piper/ROS/playback with instrumented PCM gain; no acoustic SPL measurement"}
        result["passed"] = bool("50" in states and done
                                and done[0].get("turn_id") == turn_id
                                and done[0].get("status") == "done"
                                and ratio is not None and 0.49 <= ratio <= 0.51)
    finally:
        executor.remove_node(observer)
        executor.remove_node(tts)
        observer.destroy_node()
        tts.destroy_node()
        executor.shutdown(timeout_sec=5)
        rclpy.try_shutdown()
        if original_domain is None:
            os.environ.pop("ROS_DOMAIN_ID", None)
        else:
            os.environ["ROS_DOMAIN_ID"] = original_domain
        output = Path(__file__).with_name("jetson_tts_volume_ros_result.json")
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
