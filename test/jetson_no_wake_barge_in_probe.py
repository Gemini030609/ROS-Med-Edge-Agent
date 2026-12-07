"""Synthetic no-wake utterance pauses real TTS and emits an interrupt on Jetson."""

import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import wave
import numpy as np

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.tts_node import TTSNode
from utils.large_model_interface import ModelInterface


ROOT = Path(__file__).resolve().parents[1]
SINK = "med_agent_no_wake_probe"
FIRST = "测试首轮"
SECOND = "提醒我喝水"
TURN = "no-wake-old-turn"


def command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=25).stdout.strip()


def make_voice(path, text):
    model = ModelInterface()
    model.tts_model_init("local", "zh")
    voice = model.piper_stream_init()
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(voice.config.sample_rate)
        voice.synthesize_wav(text, output)


def main():
    original_source = next(line.split(": ", 1)[1] for line in command("pactl", "info").splitlines()
                           if line.startswith("Default Source: "))
    original_domain = os.environ.get("ROS_DOMAIN_ID")
    result = {"scope": "Real Jetson Vosk/Piper/ROS with virtual microphone; Agent stop event simulated"}
    module_id = None
    process = None
    tts = None
    observer = None
    executor = None
    initialized = False
    try:
        with tempfile.TemporaryDirectory(prefix="no-wake-probe-") as temp:
            voice_path = Path(temp) / "interrupt.wav"
            echo_path = Path(temp) / "echo.wav"
            noise_path = Path(temp) / "noise.wav"
            log_path = Path(temp) / "asr.log"
            make_voice(voice_path, SECOND)
            make_voice(echo_path, "请保持规律作息，睡前放松身心。")
            noise = np.random.default_rng(7).normal(0, 1700, 16000).astype(np.int16)
            with wave.open(str(noise_path), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(16000)
                output.writeframes(noise.tobytes())
            module_id = command("pactl", "load-module", "module-null-sink",
                                f"sink_name={SINK}", "rate=16000", "channels=1")
            command("pactl", "set-default-source", f"{SINK}.monitor")
            os.environ["ROS_DOMAIN_ID"] = "226"
            rclpy.init()
            initialized = True
            tts = TTSNode()
            observer = Node("no_wake_barge_in_probe")
            seen = {name: [] for name in ("asr", "interrupt", "pause", "playback")}
            timed = {name: [] for name in seen}
            def watch(key):
                def receive(msg):
                    seen[key].append(msg.data)
                    timed[key].append(time.monotonic())
                return receive
            for topic, name in (("/asr_result", "asr"), ("/asr_interrupt", "interrupt"),
                                ("/tts_pause_state", "pause"),
                                ("/tts_turn_playback_done", "playback")):
                observer.create_subscription(
                    String, topic, watch(name), 20)
            task_pub = observer.create_publisher(String, "/voice_task_done", 10)
            speech_pub = observer.create_publisher(String, "/tts_sentence_input", 20)
            executor = SingleThreadedExecutor()
            executor.add_node(tts)
            executor.add_node(observer)
            with log_path.open("w") as log:
                process = subprocess.Popen([
                    str(ROOT / "install/med_agent_cpp/lib/med_agent_cpp/asr_cpp_node"),
                    "--ros-args", "-p", f"test_command:={FIRST}",
                ], env=os.environ.copy(), stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True)
                deadline = time.monotonic() + 16
                while time.monotonic() < deadline and not seen["asr"]:
                    executor.spin_once(timeout_sec=0.1)
                    if process.poll() is not None:
                        break
                if seen["asr"]:
                    task = {"turn_id": TURN, "started_at": time.monotonic(),
                            "input_text": FIRST, "tts_expected": True}
                    for _ in range(4):
                        task_pub.publish(String(data=json.dumps(task, ensure_ascii=False)))
                        executor.spin_once(timeout_sec=0.1)
                    speech_pub.publish(String(data=f"__STREAM_START__:{TURN}"))
                    speech_pub.publish(String(data="请保持规律作息，睡前放松身心。" * 10))
                    speech_pub.publish(String(data=f"__STREAM_END__:{TURN}"))
                    deadline = time.monotonic() + 22
                    while time.monotonic() < deadline:
                        executor.spin_once(timeout_sec=0.1)
                        paplay = tts._paplay_process
                        if paplay is not None and paplay.poll() is None:
                            break
                    paplay = tts._paplay_process
                    result["old_audio_playing"] = paplay is not None and paplay.poll() is None
                    if result["old_audio_playing"]:
                        noise_player = subprocess.Popen(
                            ["paplay", f"--device={SINK}", str(noise_path)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        noise_started = time.monotonic()
                        noise_player.wait(timeout=4)
                        noise_deadline = time.monotonic() + 8
                        while time.monotonic() < noise_deadline:
                            executor.spin_once(timeout_sec=0.1)
                            noise_events = [value for value, at in
                                            zip(seen["pause"], timed["pause"])
                                            if at >= noise_started]
                            pause_seen = "pause" in noise_events
                            resume_after_pause = (not pause_seen or "resume" in
                                                  noise_events[noise_events.index("pause") + 1:])
                            if tts._playback_resume.is_set() and resume_after_pause:
                                break
                        noise_events = [value for value, at in zip(seen["pause"], timed["pause"])
                                        if at >= noise_started]
                        result["noise_pause_events"] = noise_events
                        result["noise_resumed"] = tts._playback_resume.is_set()
                        result["noise_ignored"] = not seen["interrupt"] and tts._playback_resume.is_set()
                        echo_player = subprocess.Popen(
                            ["paplay", f"--device={SINK}", str(echo_path)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        echo_deadline = time.monotonic() + 5
                        while time.monotonic() < echo_deadline:
                            executor.spin_once(timeout_sec=0.1)
                        echo_player.wait(timeout=3)
                        result["echo_ignored"] = not seen["interrupt"] and paplay.poll() is None
                        result["echo_continued"] = tts._playback_resume.is_set()
                        cooldown_deadline = time.monotonic() + 2.3
                        while time.monotonic() < cooldown_deadline:
                            executor.spin_once(timeout_sec=0.1)
                        injected_at = time.monotonic()
                        player = subprocess.Popen(
                            ["paplay", f"--device={SINK}", str(voice_path)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        deadline = time.monotonic() + 12
                        while time.monotonic() < deadline and not seen["interrupt"]:
                            executor.spin_once(timeout_sec=0.1)
                        player.wait(timeout=3)
                        pause_times = [t for t in timed["pause"] if t >= injected_at]
                        result["pause_latency_ms"] = round((pause_times[0] - injected_at) * 1000, 1) if pause_times else None
                        result["interrupt_latency_ms"] = round((timed["interrupt"][0] - injected_at) * 1000, 1) if timed["interrupt"] else None
                        if seen["interrupt"]:
                            speech_pub.publish(String(data=f"__STREAM_STOP__:{TURN}"))
                            deadline = time.monotonic() + 4
                            while time.monotonic() < deadline and not seen["playback"]:
                                executor.spin_once(timeout_sec=0.1)
                result.update({"asr": seen["asr"], "interrupt": seen["interrupt"],
                               "pause": seen["pause"],
                               "playback": [json.loads(x) for x in seen["playback"]],
                               "asr_log_tail": log_path.read_text(errors="replace")[-1600:]})
                result["passed"] = bool(result.get("old_audio_playing")
                                        and result.get("echo_ignored")
                                        and result.get("echo_continued")
                                        and result.get("noise_ignored")
                                        and seen["interrupt"] and "pause" in seen["pause"]
                                        and any(x.get("status") == "stopped" and x.get("turn_id") == TURN
                                                for x in result["playback"]))
    except Exception as exc:
        result.update({"passed": False, "error": f"{type(exc).__name__}: {exc}"})
    finally:
        if tts and tts._paplay_process and tts._paplay_process.poll() is None:
            tts._on_control(String(data="stop"))
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        if executor is not None:
            executor.remove_node(observer)
            executor.remove_node(tts)
            executor.shutdown(timeout_sec=5)
        if observer is not None:
            observer.destroy_node()
        if tts is not None:
            tts.destroy_node()
        if initialized:
            rclpy.try_shutdown()
        if original_domain is None:
            os.environ.pop("ROS_DOMAIN_ID", None)
        else:
            os.environ["ROS_DOMAIN_ID"] = original_domain
        try:
            command("pactl", "set-default-source", original_source)
        finally:
            if module_id is not None:
                command("pactl", "unload-module", module_id)
        result["source_restored"] = original_source in command("pactl", "info")
        Path(__file__).with_name("jetson_no_wake_barge_in_result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
    if not result["passed"] or not result["source_restored"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
