"""Run one synthetic voice turn through C++ ASR, ROS Agent and ROS TTS."""

import audioop
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import time
import wave

import rclpy
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode
from med_agent.asr_node import ASRNode
from med_agent.tts_node import TTSNode
from utils.large_model_interface import ModelInterface


ROOT = Path(__file__).resolve().parents[1]
MODEL = Path(
    "/home/jetson/mydata/projects/aibot_project/aibot/asr/data_vosk/"
    "vosk-model-small-cn-0.22"
)
PROMPT = "你好你好，提醒我喝水。"


def synthesize_and_recognize(temp: Path):
    client = ModelInterface()
    client.tts_model_init("local", "zh")
    voice = client.piper_stream_init()
    synthesize = (getattr(voice, "synthesize_wav", None)
                  or getattr(voice, "synthesize", None))
    if not callable(synthesize):
        raise RuntimeError("Piper WAV synthesis unavailable")
    wav_path = temp / "prompt.wav"
    started = time.monotonic()
    with wave.open(str(wav_path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(voice.config.sample_rate)
        synthesize(PROMPT, output)
    synthesis_ms = round((time.monotonic() - started) * 1000, 2)
    with wave.open(str(wav_path), "rb") as source:
        frames = source.readframes(source.getnframes())
        pcm, _ = audioop.ratecv(frames, 2, source.getnchannels(),
                                source.getframerate(), 16000, None)
    peak = audioop.max(frames, 2)
    if not pcm or not peak:
        raise RuntimeError("Piper produced silent audio")

    library = ROOT / "install" / "med_agent_cpp" / "lib"
    binary = temp / "asr_cpp_pcm_probe"
    subprocess.run([
        "g++", "-std=c++17", "-O2",
        "-I", str(ROOT / "src" / "med_agent_cpp" / "include"),
        str(ROOT / "test" / "asr_cpp_pcm_probe.cpp"),
        "-L", str(library), f"-Wl,-rpath,{library}",
        "-lmed_agent_cpp_core", "-o", str(binary),
    ], check=True, timeout=30)
    started = time.monotonic()
    process = subprocess.run([str(binary), str(MODEL)], input=pcm,
                             capture_output=True, check=True, timeout=30)
    recognition_ms = round((time.monotonic() - started) * 1000, 2)
    recognized = json.loads(process.stdout.decode("utf-8")).get("text", "")
    return recognized, {
        "wav_sha256": hashlib.sha256(wav_path.read_bytes()).hexdigest(),
        "wav_bytes": wav_path.stat().st_size,
        "peak": peak,
        "synthesis_ms": synthesis_ms,
        "asr_ms": recognition_ms,
    }


def run_ros_turn(recognized: str):
    with tempfile.TemporaryDirectory(prefix="med-agent-voice-ros-") as ros_home:
        os.environ["ROS_HOME"] = ros_home
        rclpy.init(args=[
            "--ros-args", "-p", "rag_enabled:=false",
            "-p", "long_memory_enabled:=false",
            "-p", "power_l2_enabled:=false",
            "-p", "stream_enabled:=true",
        ])
        times = {}
        agent = AgentNode()

        class TimedTTSNode(TTSNode):
            def _on_sentence(self, msg):
                if msg.data != "__STREAM_END__":
                    times.setdefault("tts_callback", time.monotonic())
                super()._on_sentence(msg)

        tts = TimedTTSNode()
        observer = Node("synthetic_voice_turn_observer")
        seen = {"text": [], "sentences": [], "task_done": [], "playback_done": [],
                "voice_task_done": [], "tts_turn_playback_done": []}
        produce = tts._pcm_relay.produce
        consume = tts._pcm_relay.consume

        def timed_produce(samples):
            times.setdefault("pcm_produce", time.monotonic())
            return produce(samples)

        def timed_consume(*args, **kwargs):
            samples = consume(*args, **kwargs)
            if samples is not None:
                times.setdefault("pcm_consume", time.monotonic())
            return samples

        tts._pcm_relay.produce = timed_produce
        tts._pcm_relay.consume = timed_consume
        if tts._piper_voice is not None:
            synthesize = getattr(tts._piper_voice, "synthesize_wav", None)
            if callable(synthesize):
                def timed_synthesize(*args, **kwargs):
                    times.setdefault("synth_start", time.monotonic())
                    return synthesize(*args, **kwargs)
                tts._piper_voice.synthesize_wav = timed_synthesize

        def watch(key):
            def callback(msg):
                seen[key].append(msg.data)
                times.setdefault(key, time.monotonic())
            return callback

        for topic, key in [
            ("/text_response", "text"),
            ("/tts_sentence_input", "sentences"),
            ("/task_done", "task_done"),
            ("/tts_playback_done", "playback_done"),
            ("/voice_task_done", "voice_task_done"),
            ("/tts_turn_playback_done", "tts_turn_playback_done"),
        ]:
            observer.create_subscription(String, topic, watch(key), 20)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        executor = MultiThreadedExecutor(num_threads=4)
        for node in (agent, tts, observer):
            executor.add_node(node)
        try:
            for _ in range(10):
                executor.spin_once(timeout_sec=0.1)
            started = time.monotonic()
            publisher.publish(String(data=recognized))
            while time.monotonic() - started < 60:
                executor.spin_once(timeout_sec=0.2)
                if seen["task_done"] and seen["playback_done"]:
                    break
            for _ in range(5):
                executor.spin_once(timeout_sec=0.05)
            return {
                "recognized_text": recognized,
                "response": seen["text"][-1] if seen["text"] else "",
                "sentences": seen["sentences"],
                "task_done": seen["task_done"],
                "playback_done": seen["playback_done"],
                "voice_task_done": seen["voice_task_done"],
                "tts_turn_playback_done": seen["tts_turn_playback_done"],
                "first_response_ms": round((times["text"] - started) * 1000, 2)
                if "text" in times else None,
                "first_sentence_ms": round((times["sentences"] - started) * 1000, 2)
                if "sentences" in times else None,
                "tts_callback_ms": round((times["tts_callback"] - started) * 1000, 2)
                if "tts_callback" in times else None,
                "task_done_ms": round((times["task_done"] - started) * 1000, 2)
                if "task_done" in times else None,
                "synth_start_ms": round((times["synth_start"] - started) * 1000, 2)
                if "synth_start" in times else None,
                "pcm_produce_ms": round((times["pcm_produce"] - started) * 1000, 2)
                if "pcm_produce" in times else None,
                "pcm_consume_ms": round((times["pcm_consume"] - started) * 1000, 2)
                if "pcm_consume" in times else None,
                "playback_done_ms": round((times["playback_done"] - started) * 1000, 2)
                if "playback_done" in times else None,
                "tts_produced": tts._pcm_relay.produced,
                "tts_consumed": tts._pcm_relay.consumed,
            }
        finally:
            for node in (observer, tts, agent):
                executor.remove_node(node)
                node.destroy_node()
            rclpy.try_shutdown()


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-synthetic-voice-") as temp:
        recognized, audio = synthesize_and_recognize(Path(temp))
    wake_word, command = ASRNode._strip_wake_prefix(recognized)
    if not wake_word or not command or "提醒" not in command.replace(" ", ""):
        raise RuntimeError(f"Synthetic prompt was not recognized: {recognized!r}")
    ros = run_ros_turn(command)
    passed = (bool(wake_word) and bool(command)
              and bool(ros["response"]) and "时间" in ros["response"]
              and ros["task_done"] == ["done"]
              and ros["playback_done"] == ["done"]
              and len(ros["sentences"]) == 2
              and ros["sentences"][0] == ros["response"]
              and ros["sentences"][1].startswith("__STREAM_END__:")
              and ros["tts_produced"] == ros["tts_consumed"] == 1)
    voice_done = (json.loads(ros["voice_task_done"][0])
                  if ros["voice_task_done"] else {})
    tts_done = (json.loads(ros["tts_turn_playback_done"][0])
                if ros["tts_turn_playback_done"] else {})
    passed = (passed and voice_done.get("turn_id")
              and voice_done.get("turn_id") == tts_done.get("turn_id")
              and tts_done.get("status") == "done")
    result = {
        "device": "192.168.0.100",
        "test": "synthetic Piper to C++ Vosk to ROS Agent to Piper TTS",
        "prompt": PROMPT,
        "wake_word": wake_word,
        "command_after_wake": command,
        "asr_exact_match": re.sub(r"\W", "", recognized) == re.sub(r"\W", "", PROMPT),
        "audio": audio,
        "ros": ros,
        "passed": passed,
        "scope": "File-fed ASR and ROS topics; no physical microphone or acoustic speaker measurement",
    }
    Path(__file__).with_name("jetson_synthetic_voice_turn_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("SYNTHETIC_VOICE_RESULT=" + json.dumps(result, ensure_ascii=True))
    if not passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
