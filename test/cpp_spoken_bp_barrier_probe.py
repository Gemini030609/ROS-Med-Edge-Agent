"""Spoken blood pressure is masked before it reaches the cloud, then restored for playback."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

ROOT = Path(os.environ.get("MED_AGENT_WS", Path.home() / "Desktop/med-agent_ws"))
BIN = ROOT / "install/med_agent_cpp/lib/med_agent_cpp"
MODEL = ROOT / "src/med_agent/MODELS/tts/zh/zh_CN-huayan-medium.onnx"
PIPER = ROOT / "med-agent/bin/piper"
PROMPT = "你好你好，请详细解释为什么血压一百四十比九十"
SINK = "med_agent_synth_bp"
CLOUD_BODIES: list[str] = []


class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        CLOUD_BODIES.append(raw)
        try:
            messages = json.loads(raw).get("messages", [])
            echoed = next(item.get("content", "") for item in reversed(messages) if item.get("role") == "user")
        except (json.JSONDecodeError, StopIteration, AttributeError):
            echoed = "已按区间说明。"
        payload = json.dumps({"choices": [{"message": {"content": echoed}}]}, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args) -> None:
        return


def run(args, timeout=60, check=True):
    completed = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    if check and completed.returncode != 0:
        raise RuntimeError(completed.stderr or completed.stdout)
    return completed.stdout.strip()


def user_text(body: str) -> str:
    try:
        messages = json.loads(body).get("messages", [])
        return next(item.get("content", "") for item in reversed(messages) if item.get("role") == "user")
    except (json.JSONDecodeError, StopIteration, AttributeError):
        return body


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "224"
    source_info = run(["pactl", "info"])
    original = next(line.split(": ", 1)[1] for line in source_info.splitlines() if line.startswith("Default Source: "))
    module_id = None
    processes = []
    work = Path("/tmp/patent-spoken-bp-barrier")
    work.mkdir(exist_ok=True)
    cloud = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    threading.Thread(target=cloud.serve_forever, daemon=True).start()
    try:
        prompt_wav = work / "prompt.wav"
        completed = subprocess.run(
            [str(PIPER), "--model", str(MODEL), "--output_file", str(prompt_wav)],
            input=PROMPT + "\n", text=True, capture_output=True, timeout=60)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr or "piper failed")
        with wave.open(str(prompt_wav), "rb") as source:
            frames = source.readframes(source.getnframes())
            rate, channels, width = source.getframerate(), source.getnchannels(), source.getsampwidth()
        silence = b"\x00" * rate * channels * width
        with wave.open(str(prompt_wav), "wb") as output:
            output.setnchannels(channels)
            output.setsampwidth(width)
            output.setframerate(rate)
            output.writeframes(silence + frames + silence)
        module_id = run(["pactl", "load-module", "module-null-sink", f"sink_name={SINK}", "rate=16000", "channels=1"])
        run(["pactl", "set-default-source", f"{SINK}.monitor"])
        env = os.environ.copy()
        env.update({
            "ROS_DOMAIN_ID": "224",
            "ROS_HOME": str(work / "ros"),
            "MED_AGENT_WS": str(ROOT),
            "DEEPSEEK_API_KEY": "probe",
            "MED_AGENT_CLOUD_BASE_URL": f"http://127.0.0.1:{cloud.server_address[1]}/v1/chat/completions",
            "MED_AGENT_CLOUD_MODEL": "deepseek-chat",
        })
        vosk_lib = ROOT / "med-agent/lib/python3.10/site-packages/vosk"
        env["LD_LIBRARY_PATH"] = f"{vosk_lib}:{env.get('LD_LIBRARY_PATH', '')}"
        processes = [
            subprocess.Popen([str(BIN / "asr_cpp_node"), "--ros-args", "-p", "noise_suppression_enabled:=true",
                              "-p", "wake_ack_enabled:=false"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True),
            subprocess.Popen([str(BIN / "agent_cpp_node"), "--ros-args", "-p", "rag_enabled:=false",
                              "-p", "power_apply:=false"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True),
            subprocess.Popen([str(BIN / "tts_cpp_node"), "--ros-args", "-p", f"piper_command:={PIPER}",
                              "-p", f"tts_model_path:={MODEL}", "-p", f"tts_config_path:={MODEL}.json",
                              "-p", f"output_dir:={work}"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True),
        ]
        rclpy.init()
        node = Node("spoken_bp_barrier")
        heard = []
        answers = []
        node.create_subscription(String, "/asr_result", lambda msg: heard.append(msg.data), 20)
        node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
        time.sleep(2.5)
        run(["paplay", f"--device={SINK}", str(prompt_wav)], timeout=30)
        deadline = time.time() + 40
        while time.time() < deadline and not (heard and answers and CLOUD_BODIES):
            rclpy.spin_once(node, timeout_sec=0.2)
        deadline = time.time() + 20
        wavs = []
        while time.time() < deadline:
            wavs = [item for item in work.glob("tts_*.wav") if item.stat().st_size > 1000]
            if wavs:
                break
            rclpy.spin_once(node, timeout_sec=0.2)
        sent = user_text(CLOUD_BODIES[-1]) if CLOUD_BODIES else ""
        asr_text = heard[-1] if heard else ""
        try:
            asr_text = json.loads(asr_text).get("text", asr_text)
        except json.JSONDecodeError:
            pass
        answer = answers[-1] if answers else ""
        report = {
            "asr": asr_text,
            "sent": sent,
            "answer": answer,
            "wav_bytes": wavs[0].stat().st_size if wavs else 0,
        }
        ok = (
            "血压" in asr_text
            and "一百四十" not in sent
            and "140" not in sent
            and "血压（偏高区间）" in sent
            and "血压一百四十比九十" in answer
            and report["wav_bytes"] > 1000
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        return 0 if ok else 1
    finally:
        cloud.shutdown()
        for process in processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
        try:
            run(["pactl", "set-default-source", original], check=False)
        finally:
            if module_id:
                run(["pactl", "unload-module", module_id], check=False)


if __name__ == "__main__":
    raise SystemExit(main())
