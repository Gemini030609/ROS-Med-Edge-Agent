"""Inject one Piper utterance into the launched C++ ASR via PulseAudio."""

import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import wave

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

from utils.large_model_interface import ModelInterface


ROOT = Path(__file__).resolve().parents[1]
PROMPT = "你好你好，提醒我喝水。"
SINK = "med_agent_asr_test"


def command(*args, timeout=30):
    return subprocess.run(args, check=True, text=True, capture_output=True,
                          timeout=timeout).stdout.strip()


def make_prompt(path):
    model = ModelInterface()
    model.tts_model_init("local", "zh")
    voice = model.piper_stream_init()
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(voice.config.sample_rate)
        voice.synthesize_wav(PROMPT, output)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    source_info = command("pactl", "info")
    original_source = next(line.split(": ", 1)[1] for line in source_info.splitlines()
                           if line.startswith("Default Source: "))
    module_id = None
    launch = None
    log_path = Path(tempfile.gettempdir()) / "med-agent-cpp-asr-virtual.log"
    result = {"device": "192.168.0.100", "prompt": PROMPT,
              "mode": "PulseAudio virtual microphone feeding production C++ ASR"}
    try:
        with tempfile.TemporaryDirectory(prefix="med-agent-virtual-asr-") as temp:
            wav_path = Path(temp) / "prompt.wav"
            result["wav_sha256"] = make_prompt(wav_path)
            result["wav_bytes"] = wav_path.stat().st_size
            module_id = command("pactl", "load-module", "module-null-sink",
                                f"sink_name={SINK}", "rate=16000", "channels=1")
            command("pactl", "set-default-source", f"{SINK}.monitor")

            env = dict(os.environ, ROS_DOMAIN_ID="218")
            original_ros_domain = os.environ.get("ROS_DOMAIN_ID")
            os.environ["ROS_DOMAIN_ID"] = "218"
            with log_path.open("w", encoding="utf-8") as log:
                launch = subprocess.Popen(
                    ["ros2", "launch", "med_agent", "med_agent.launch.py",
                     "profile:=voice", "cpu_affinity:=false"],
                    cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True)
                rclpy.init()
                node = Node("cpp_asr_virtual_source_probe")
                seen = {name: [] for name in ("asr", "text", "task", "voice_task",
                                              "playback", "turn_playback")}

                def watch(name):
                    return lambda msg: seen[name].append((time.monotonic(), msg.data))

                for topic, name in (
                    ("/asr_result", "asr"), ("/text_response", "text"),
                    ("/task_done", "task"), ("/voice_task_done", "voice_task"),
                    ("/tts_playback_done", "playback"),
                    ("/tts_turn_playback_done", "turn_playback"),
                ):
                    node.create_subscription(String, topic, watch(name), 20)
                try:
                    deadline = time.monotonic() + 45
                    while time.monotonic() < deadline:
                        rclpy.spin_once(node, timeout_sec=0.2)
                        text = log_path.read_text(encoding="utf-8", errors="replace")
                        if "C++ ASR Node" in text and "TTS Node initialization completed" in text:
                            break
                        if launch.poll() is not None:
                            raise RuntimeError("ROS launch exited during startup")
                    else:
                        raise TimeoutError("C++ ASR/TTS startup timed out")
                    for _ in range(10):
                        rclpy.spin_once(node, timeout_sec=0.1)
                    started = time.monotonic()
                    command("paplay", f"--device={SINK}", str(wav_path), timeout=20)
                    deadline = time.monotonic() + 45
                    while time.monotonic() < deadline and not seen["turn_playback"]:
                        rclpy.spin_once(node, timeout_sec=0.2)
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        if "BACK TO SLEEP (playback_done)" in log_path.read_text(
                                encoding="utf-8", errors="replace"):
                            break
                        rclpy.spin_once(node, timeout_sec=0.2)
                    voice = json.loads(seen["voice_task"][0][1]) if seen["voice_task"] else {}
                    playback = (json.loads(seen["turn_playback"][0][1])
                                if seen["turn_playback"] else {})
                    result.update({
                        "asr_text": [value for _, value in seen["asr"]],
                        "response": [value for _, value in seen["text"]],
                        "legacy_task_done": [value for _, value in seen["task"]],
                        "legacy_playback_done": [value for _, value in seen["playback"]],
                        "voice_turn_id": voice.get("turn_id"),
                        "tts_turn_id": playback.get("turn_id"),
                        "tts_status": playback.get("status"),
                        "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                    })
                    result["passed"] = bool(
                        result["asr_text"] and result["response"]
                        and voice.get("turn_id")
                        and voice.get("turn_id") == playback.get("turn_id")
                        and playback.get("status") == "done")
                finally:
                    node.destroy_node()
                    rclpy.try_shutdown()
    except Exception as exc:
        result["passed"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if "original_ros_domain" in locals():
            if original_ros_domain is None:
                os.environ.pop("ROS_DOMAIN_ID", None)
            else:
                os.environ["ROS_DOMAIN_ID"] = original_ros_domain
        if launch is not None and launch.poll() is None:
            os.killpg(launch.pid, signal.SIGTERM)
            try:
                launch.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(launch.pid, signal.SIGKILL)
                launch.wait(timeout=5)
        try:
            command("pactl", "set-default-source", original_source)
        finally:
            if module_id is not None:
                command("pactl", "unload-module", module_id)
        text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        result["cpp_gate_playback_unlock"] = "BACK TO SLEEP (playback_done)" in text
        result["cpp_gate_timeout_unlock"] = "BACK TO SLEEP (playback_timeout)" in text
        result["source_restored"] = original_source in command("pactl", "info")
        result["scope"] = "Synthetic WAV through virtual PulseAudio input; no physical microphone or ASR accuracy estimate"
        Path(__file__).with_name("jetson_cpp_asr_virtual_source_result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("CPP_ASR_VIRTUAL_RESULT=" + json.dumps(result, ensure_ascii=True))
    if not (result["passed"] and result["cpp_gate_playback_unlock"]
            and result["source_restored"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
