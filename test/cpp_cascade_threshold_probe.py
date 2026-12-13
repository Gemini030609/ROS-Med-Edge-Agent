"""Lowering the confidence gate adopts a weak but compliant local answer in full."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

ROOT = Path(os.environ.get("MED_AGENT_WS", Path.home() / "Desktop/med-agent_ws"))
BIN = ROOT / "install/med_agent_cpp/lib/med_agent_cpp"
MODEL = ROOT / "src/med_agent/MODELS/tts/zh/zh_CN-huayan-medium.onnx"
PIPER = ROOT / "med-agent/bin/piper"
FULL = "斑马的说明已经足够，可以按端侧答案直接播报。"


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "204"
    home = Path("/tmp/patent-cascade-threshold-home")
    audio = home / "audio"
    kb = home / "kb"
    audio.mkdir(parents=True, exist_ok=True)
    kb.mkdir(parents=True, exist_ok=True)
    (kb / "note.md").write_text("斑马只出现一次。\n", encoding="utf-8")
    for stale in audio.glob("tts_*.wav"):
        stale.unlink()
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "204", "ROS_HOME": str(home), "MED_AGENT_WS": str(ROOT)})
    agent = subprocess.Popen(
        [str(BIN / "agent_cpp_node"), "--ros-args",
         "-p", "power_apply:=false",
         "-p", "network_quality:=offline",
         "-p", "cascade_confidence_min:=0.4",
         "-p", f"kb_root:={kb}",
         "-p", f"debug_local_answer:={FULL}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    tts = subprocess.Popen(
        [str(BIN / "tts_cpp_node"), "--ros-args",
         "-p", f"piper_command:={PIPER}",
         "-p", f"tts_model_path:={MODEL}",
         "-p", f"tts_config_path:={MODEL}.json",
         "-p", f"output_dir:={audio}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    rclpy.init()
    node = Node("cascade_threshold_probe")
    answers = []
    cards = []
    spoken = []
    node.create_subscription(String, "/text_response", lambda msg: answers.append(msg.data), 10)
    node.create_subscription(String, "/display_card", lambda msg: cards.append(msg.data), 10)
    node.create_subscription(String, "/tts_sentence_input", lambda msg: spoken.append(msg.data), 20)
    speech = node.create_publisher(String, "/asr_result", 10)
    try:
        time.sleep(1.5)
        speech.publish(String(data="帮我看看斑马"))
        deadline = time.time() + 8
        while time.time() < deadline and not (answers and cards and spoken):
            rclpy.spin_once(node, timeout_sec=0.1)
        deadline = time.time() + 25
        wavs = []
        while time.time() < deadline:
            wavs = [item for item in audio.glob("tts_*.wav") if item.stat().st_size > 1000]
            if wavs:
                break
            rclpy.spin_once(node, timeout_sec=0.1)
        card = json.loads(cards[-1]) if cards else {}
        said = "".join(item for item in spoken if not item.startswith("__STREAM_"))
        report = {
            "speech": card.get("speech", ""),
            "display": card.get("display", ""),
            "low_confidence": card.get("low_confidence"),
            "text": answers[-1] if answers else "",
            "said": said,
            "wav_bytes": wavs[0].stat().st_size if wavs else 0,
        }
        ok = (
            report["low_confidence"] is False
            and report["speech"] == FULL
            and report["display"] == FULL
            and report["text"] == FULL
            and report["said"] == FULL
            and "仅供参考" not in report["said"]
            and report["wav_bytes"] > 1000
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        for proc in (agent, tts):
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
