#!/usr/bin/env python3
"""Drive the C++ ASR → Agent → Piper TTS path with synthesized speech.

No physical microphone. Piper writes a wake-word utterance, PulseAudio
plays it into a null sink, and the production C++ ASR opens that monitor
as its input. The script restores the previous default source on exit.
"""
import json
import os
import signal
import subprocess
import time
import wave
from pathlib import Path

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import String


ROOT = Path(os.environ.get("MED_AGENT_WS", Path.home() / "Desktop/med-agent_ws"))
BIN = ROOT / "install/med_agent_cpp/lib/med_agent_cpp"
MODEL = ROOT / "src/med_agent/MODELS/tts/zh/zh_CN-huayan-medium.onnx"
PIPER = ROOT / "med-agent/bin/piper"
PROMPT = os.environ.get("SYNTH_PROMPT", "你好你好，提醒我晚上八点喝水")
SINK = "med_agent_synth_voice"
DOMAIN = os.environ.get("ROS_DOMAIN_ID", "93")


def run(args, timeout=60, check=True):
    completed = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    if check and completed.returncode != 0:
        raise RuntimeError(f"{args}: {completed.stderr or completed.stdout}")
    return completed.stdout.strip()


def synthesize(path: Path) -> None:
    completed = subprocess.run(
        [str(PIPER), "--model", str(MODEL), "--output_file", str(path)],
        input=PROMPT + "\n", text=True, capture_output=True, timeout=60)
    if completed.returncode != 0 or not path.is_file() or path.stat().st_size < 1000:
        raise RuntimeError(completed.stderr or "piper produced no audio")
    with wave.open(str(path), "rb") as source:
        frames = source.readframes(source.getnframes())
        rate = source.getframerate()
        channels = source.getnchannels()
        width = source.getsampwidth()
    silence = b"\x00" * rate * channels * width
    with wave.open(str(path), "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(width)
        output.setframerate(rate)
        output.writeframes(silence + frames + silence)


def start(name, args, log_path, env):
    log = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        args, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    process._log = log
    return process


def main():
    source_info = run(["pactl", "info"])
    original = next(line.split(": ", 1)[1] for line in source_info.splitlines()
                    if line.startswith("Default Source: "))
    module_id = None
    processes = []
    result = {"prompt": PROMPT, "domain": DOMAIN, "model": str(MODEL)}
    work = Path("/tmp/med-agent-synth-voice")
    work.mkdir(exist_ok=True)
    for stale in work.glob("tts_*.wav"):
        stale.unlink()
    try:
        wav = work / "prompt.wav"
        synthesize(wav)
        result["wav_bytes"] = wav.stat().st_size
        module_id = run(["pactl", "load-module", "module-null-sink",
                         f"sink_name={SINK}", "rate=16000", "channels=1"])
        run(["pactl", "set-default-source", f"{SINK}.monitor"])
        env = os.environ.copy()
        env["ROS_DOMAIN_ID"] = DOMAIN
        os.environ["ROS_DOMAIN_ID"] = DOMAIN
        env["MED_AGENT_WS"] = str(ROOT)
        env.setdefault("LD_LIBRARY_PATH", "")
        vosk_lib = ROOT / "med-agent/lib/python3.10/site-packages/vosk"
        env["LD_LIBRARY_PATH"] = f"{vosk_lib}:{env['LD_LIBRARY_PATH']}"
        processes = [
            start("asr", [str(BIN / "asr_cpp_node"), "--ros-args",
                          "-p", "noise_suppression_enabled:=true",
                          "-p", "wake_ack_enabled:=true"],
                  work / "asr.log", env),
            start("agent", [str(BIN / "agent_cpp_node")], work / "agent.log", env),
            start("tts", [str(BIN / "tts_cpp_node"), "--ros-args",
                          "-p", f"piper_command:={PIPER}",
                          "-p", f"tts_model_path:={MODEL}",
                          "-p", f"tts_config_path:={MODEL}.json",
                          "-p", f"output_dir:={work}"],
                  work / "tts.log", env),
        ]
        rclpy.init()
        node = Node("synth_voice_session")
        seen = {key: [] for key in ("asr", "text", "hitl", "turn", "trace", "card")}
        for topic, key in (("/asr_result", "asr"), ("/text_response", "text"),
                           ("/hitl_approval_request", "hitl"),
                           ("/tts_turn_playback_done", "turn"),
                           ("/display_card", "card")):
            node.create_subscription(String, topic, lambda msg, key=key: seen[key].append(msg.data), 20)
        trace_qos = QoSProfile(depth=4, reliability=ReliabilityPolicy.RELIABLE,
                               durability=DurabilityPolicy.TRANSIENT_LOCAL)
        node.create_subscription(String, "/continuity_trace",
                                 lambda msg: seen["trace"].append(msg.data), trace_qos)
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.2)
            asr_log = (work / "asr.log").read_text(encoding="utf-8", errors="replace")
            agent_log = (work / "agent.log").read_text(encoding="utf-8", errors="replace")
            if "Audio device" in asr_log and "C++ Agent ready" in agent_log:
                break
        else:
            raise TimeoutError("ASR or Agent did not become ready")
        run(["paplay", f"--device={SINK}", str(wav)], timeout=30)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and not (seen["asr"] and seen["text"]):
            rclpy.spin_once(node, timeout_sec=0.2)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not seen["turn"]:
            rclpy.spin_once(node, timeout_sec=0.2)
        wavs = sorted(work.glob("tts_*.wav"))
        def show(raw: str) -> str:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                return raw
            if isinstance(parsed, dict) and "text" in parsed:
                return parsed["text"]
            return raw

        result.update({
            "asr": [show(item) for item in seen["asr"]],
            "asr_session": [json.loads(item).get("session_id", "") for item in seen["asr"] if item.startswith("{")],
            "response": seen["text"],
            "hitl": seen["hitl"],
            "turn": seen["turn"],
            "cards": [json.loads(item).get("title") for item in seen["card"]],
            "trace_session": [
                json.loads(item).get("session_id", "") for item in seen["trace"] if item.startswith("{")
            ],
            "entities": [
                json.loads(item).get("semantic_checkpoint", {}).get("entities_generalized", [])
                for item in seen["trace"] if item.startswith("{")
            ],
            "tts_wavs": [{"name": item.name, "bytes": item.stat().st_size} for item in wavs],
            "asr_log_tail": (work / "asr.log").read_text(encoding="utf-8", errors="replace")[-1500:],
        })
        result["passed"] = bool(
            seen["asr"] and seen["text"] and len(wavs) == 1 and wavs[0].stat().st_size > 1000)
        node.destroy_node()
        rclpy.shutdown()
    except Exception as exc:
        result["passed"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        for process in processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
            if getattr(process, "_log", None):
                process._log.close()
        try:
            run(["pactl", "set-default-source", original], check=False)
        finally:
            if module_id:
                run(["pactl", "unload-module", module_id], check=False)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result.get("passed") else 1)


if __name__ == "__main__":
    main()
