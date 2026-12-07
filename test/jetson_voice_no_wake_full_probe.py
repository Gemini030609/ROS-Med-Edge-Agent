"""Barge into a real local-model answer using synthetic speech as microphone input."""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time
import wave

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

from utils.large_model_interface import ModelInterface
from jetson_one_click_full_profile import stop_owned_model


ROOT = Path(__file__).resolve().parents[1]
RESULT = Path(__file__).with_name("jetson_voice_no_wake_full_result.json")
LOG = Path(__file__).with_name("jetson_voice_no_wake_full.log")
SINK = "med_agent_barge_test"
FIRST = "请用六句话介绍睡眠环境、睡前习惯以及改善睡眠的方法。"
FIRST_SPOKEN = "你好你好，" + FIRST
SECOND = "提醒我喝水。"
LONG_SPEECH = "我正在介绍睡眠环境和睡前习惯，请听完这一段详细说明。" * 12


def command(*args, timeout=20):
    return subprocess.run(args, check=True, capture_output=True, text=True,
                          timeout=timeout).stdout.strip()


def port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def paplay_running():
    return subprocess.run(["pgrep", "-x", "paplay"],
                          stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def make_voice(path, sentence):
    model = ModelInterface()
    model.tts_model_init("local", "zh")
    voice = model.piper_stream_init()
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(voice.config.sample_rate)
        voice.synthesize_wav(sentence, output)


def main():
    result = {"device": "192.168.0.100", "first_prompt": FIRST,
              "interrupt_prompt": SECOND, "test": "synthetic voice barge-in during local answer playback"}
    if port_open(9099) or port_open(8080):
        raise SystemExit("Ports 9099 and 8080 must be free")
    original_source = next(line.split(": ", 1)[1] for line in command("pactl", "info").splitlines()
                           if line.startswith("Default Source: "))
    original_domain = os.environ.get("ROS_DOMAIN_ID")
    module_id = None
    process = None
    node = None
    ros_started = False
    with tempfile.TemporaryDirectory(prefix="med-agent-barge-") as home:
        pid_file = Path(home) / "llama-server.pid"
        voice_path = Path(home) / "interrupt.wav"
        first_voice_path = Path(home) / "first.wav"
        try:
            make_voice(voice_path, SECOND)
            make_voice(first_voice_path, FIRST_SPOKEN)
            module_id = command("pactl", "load-module", "module-null-sink",
                                f"sink_name={SINK}", "rate=16000", "channels=1")
            command("pactl", "set-default-source", f"{SINK}.monitor")
            env = dict(os.environ, ROS_HOME=home, ROS_DOMAIN_ID="230",
                       LLAMA_PID_FILE=str(pid_file), MED_AGENT_CPU_AFFINITY="0")
            os.environ["ROS_DOMAIN_ID"] = "230"
            os.environ["ROS_HOME"] = home
            with LOG.open("w", encoding="utf-8") as log:
                process = subprocess.Popen(
                    ["bash", str(ROOT / "scripts/check_and_start.sh"),
                     "--start", "--no-build", "--profile", "full"],
                    cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True)
            rclpy.init()
            ros_started = True
            node = Node("voice_barge_in_probe")
            seen = {name: [] for name in ("asr", "sentence", "text", "voice", "playback", "interrupt")}
            for topic, name in (("/tts_sentence_input", "sentence"),
                                ("/asr_result", "asr"),
                                ("/text_response", "text"),
                                ("/voice_task_done", "voice"),
                                ("/tts_turn_playback_done", "playback"),
                                ("/asr_interrupt", "interrupt")):
                node.create_subscription(String, topic,
                    lambda msg, key=name: seen[key].append((time.monotonic(), msg.data)), 20)
            speech_pub = node.create_publisher(String, "/tts_sentence_input", 20)
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline:
                rclpy.spin_once(node, timeout_sec=0.2)
                if process.poll() is not None:
                    raise RuntimeError(f"launcher exited {process.returncode}")
                log_text = LOG.read_text(encoding="utf-8", errors="replace")
                if (port_open(9099) and "C++ ASR Node" in log_text
                        and "Dual-loop Agent ready" in log_text):
                    break
            else:
                raise TimeoutError("local model or Agent did not start")
            command("paplay", f"--device={SINK}", str(first_voice_path), timeout=20)
            first_started = time.monotonic()
            deadline = first_started + 110
            first_turn_id = None
            while time.monotonic() < deadline:
                rclpy.spin_once(node, timeout_sec=0.2)
                starts = [value for _, value in seen["sentence"]
                          if value.startswith("__STREAM_START__:")]
                if starts:
                    first_turn_id = starts[0].split(":", 1)[1]
                    break
            else:
                raise TimeoutError("first voice command never reached Agent")
            deadline = time.monotonic() + 8
            while speech_pub.get_subscription_count() == 0 and time.monotonic() < deadline:
                rclpy.spin_once(node, timeout_sec=0.2)
            speech_pub.publish(String(data=LONG_SPEECH))
            deadline = time.monotonic() + 25
            while not paplay_running() and time.monotonic() < deadline:
                rclpy.spin_once(node, timeout_sec=0.2)
            if not paplay_running():
                raise TimeoutError("controlled first speech did not start playback")
            result["first_playback_observed"] = True
            result["first_turn_id"] = first_turn_id
            result["first_output_source"] = "synthetic long speech through production Piper TTS"
            result["first_asr_texts"] = [value for _, value in seen["asr"]]
            result["interrupt_sent_during_playback_ms"] = round(
                (time.monotonic() - first_started) * 1000, 2)
            player = subprocess.Popen(["paplay", f"--device={SINK}", str(voice_path)],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            player.wait(timeout=20)
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline:
                rclpy.spin_once(node, timeout_sec=0.2)
                plays = [json.loads(value) for _, value in seen["playback"]]
                if any(item.get("status") == "stopped" for item in plays) and any(
                        item.get("status") == "done" for item in plays):
                    break
            result["interrupt_texts"] = [value for _, value in seen["interrupt"]]
            result["playback_events"] = [json.loads(value) for _, value in seen["playback"]]
            result["voice_events"] = [json.loads(value) for _, value in seen["voice"]]
            result["responses"] = [value for _, value in seen["text"]]
            events = result["playback_events"]
            result["passed"] = bool(
                result["interrupt_texts"] and result["voice_events"]
                and result["responses"]
                and any(item.get("status") == "stopped" and item.get("turn_id") == first_turn_id
                        for item in events)
                and any(item.get("status") == "done" for item in events)
                and result["voice_events"][-1]["turn_id"] == events[-1].get("turn_id"))
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
            result["passed"] = False
        finally:
            if node is not None:
                node.destroy_node()
            if ros_started:
                rclpy.try_shutdown()
            if process is not None and process.poll() is None:
                process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=10)
            if port_open(9099):
                result["model_stop_status"] = stop_owned_model(pid_file)
            result["model_port_closed"] = not port_open(9099)
            result["web_port_closed"] = not port_open(8080)
            command("pactl", "set-default-source", original_source)
            if module_id is not None:
                command("pactl", "unload-module", module_id)
            result["source_restored"] = original_source in command("pactl", "info")
            if original_domain is None:
                os.environ.pop("ROS_DOMAIN_ID", None)
            else:
                os.environ["ROS_DOMAIN_ID"] = original_domain
            result["scope"] = "Real local model, ASR, Agent and Piper; synthetic voice via virtual microphone; no physical acoustic echo test"
            RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
            print("BARGE_IN=" + json.dumps(result, ensure_ascii=True))
    if not (result["passed"] and result["model_port_closed"]
            and result["web_port_closed"] and result["source_restored"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
