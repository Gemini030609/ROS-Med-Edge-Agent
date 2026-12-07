"""Pause a real Piper/PulseAudio ROS turn, then resume the same playback."""

import json
import os
from pathlib import Path
import time
from uuid import uuid4

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.tts_node import TTSNode


def process_state(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2]
    except OSError:
        return None


def main():
    original_domain = os.environ.get("ROS_DOMAIN_ID")
    os.environ["ROS_DOMAIN_ID"] = "225"
    rclpy.init(args=["--ros-args", "-p", "stream_enabled:=true"])
    tts = TTSNode()
    observer = Node("tts_pause_resume_probe")
    pauses = []
    done = []
    observer.create_subscription(String, "/tts_pause_state", lambda msg: pauses.append(msg.data), 10)
    observer.create_subscription(String, "/tts_turn_playback_done",
                                 lambda msg: done.append(json.loads(msg.data)), 10)
    speech = observer.create_publisher(String, "/tts_sentence_input", 20)
    control = observer.create_publisher(String, "/tts_control", 10)
    executor = SingleThreadedExecutor()
    executor.add_node(tts)
    executor.add_node(observer)
    result = {"scope": "Real Jetson Piper/PulseAudio process pause and resume; no microphone or SPL test"}
    try:
        turn_id = uuid4().hex
        for _ in range(5):
            executor.spin_once(timeout_sec=0.1)
        speech.publish(String(data=f"__STREAM_START__:{turn_id}"))
        speech.publish(String(data="请保持规律作息，睡前放松身心。" * 5))
        speech.publish(String(data=f"__STREAM_END__:{turn_id}"))
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.1)
            process = tts._paplay_process
            if process is not None and process.poll() is None:
                break
        process = tts._paplay_process
        result["paplay_pid"] = process.pid if process else None
        if process is not None and process.poll() is None:
            control.publish(String(data="pause"))
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and "pause" not in pauses:
                executor.spin_once(timeout_sec=0.1)
            stopped_deadline = time.monotonic() + 1
            while time.monotonic() < stopped_deadline and process_state(process.pid) != "T":
                executor.spin_once(timeout_sec=0.05)
            result["paused_process_state"] = process_state(process.pid)
            paused_at = time.monotonic()
            while time.monotonic() - paused_at < 1.2:
                executor.spin_once(timeout_sec=0.1)
            result["same_process_still_active"] = process.poll() is None
            control.publish(String(data="resume"))
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not done:
                executor.spin_once(timeout_sec=0.2)
        result.update({"pause_events": pauses, "playback_events": done})
        result["passed"] = bool(result.get("paused_process_state") == "T"
                                and result.get("same_process_still_active")
                                and pauses[:2] == ["pause", "resume"]
                                and done and done[0].get("turn_id") == turn_id
                                and done[0].get("status") == "done")
    finally:
        if tts._paplay_process and tts._paplay_process.poll() is None:
            tts._on_control(String(data="stop"))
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
        Path(__file__).with_name("jetson_tts_pause_resume_result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
