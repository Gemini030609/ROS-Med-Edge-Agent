"""A critical vital speaks through Piper and records each escalation hop latency."""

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


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "229"
    home = Path("/tmp/patent-alert-voice")
    audio = home / "audio"
    audio.mkdir(parents=True, exist_ok=True)
    for stale in audio.glob("tts_*.wav"):
        stale.unlink()
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": "229", "ROS_HOME": str(home), "MED_AGENT_WS": str(ROOT)})
    health = subprocess.Popen(
        [str(BIN / "health_runtime_cpp_node"), "--ros-args",
         "-p", f"rules_path:={ROOT / 'src/med_agent/config/medication_safety_rules.json'}",
         "-p", "audit_log_path:=/tmp/patent-alert-voice-audit.jsonl"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    tts = subprocess.Popen(
        [str(BIN / "tts_cpp_node"), "--ros-args",
         "-p", f"piper_command:={PIPER}",
         "-p", f"tts_model_path:={MODEL}",
         "-p", f"tts_config_path:={MODEL}.json",
         "-p", f"output_dir:={audio}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    rclpy.init()
    node = Node("alert_voice_probe")
    seen = {name: [] for name in ("local", "family", "emergency", "alert", "tts")}
    for topic, key in (
        ("/health_alert_local_voice", "local"),
        ("/health_alert_family_push", "family"),
        ("/health_alert_emergency_contact", "emergency"),
        ("/proactive_health_alert", "alert"),
        ("/tts_text_input", "tts"),
    ):
        node.create_subscription(String, topic, lambda msg, key=key: seen[key].append(msg.data), 10)
    pub = node.create_publisher(String, "/vital_sample", 10)
    try:
        time.sleep(1.5)
        pub.publish(String(data=json.dumps({"metric": "sbp", "value": 180, "ts": time.time()})))
        deadline = time.time() + 8
        while time.time() < deadline and not all(seen[key] for key in ("local", "family", "emergency", "alert", "tts")):
            rclpy.spin_once(node, timeout_sec=0.1)
        deadline = time.time() + 20
        wavs = []
        while time.time() < deadline:
            wavs = list(audio.glob("tts_*.wav"))
            if wavs and wavs[0].stat().st_size > 1000:
                break
            rclpy.spin_once(node, timeout_sec=0.1)
        alert = json.loads(seen["alert"][-1]) if seen["alert"] else {}
        steps = alert.get("escalation_steps", [])
        local_msg = json.loads(seen["local"][-1]) if seen["local"] else {}
        report = {
            "channels": [step.get("channel") for step in steps],
            "latencies": [step.get("latency_ms") for step in steps],
            "local_step_latency": (local_msg.get("escalation_steps") or [{}])[0].get("latency_ms"),
            "level": alert.get("level"),
            "spoken": seen["tts"][-1] if seen["tts"] else "",
            "wav_bytes": wavs[0].stat().st_size if wavs else 0,
        }
        ok = (
            report["channels"] == ["local_voice", "family_push", "emergency_contact"]
            and report["latencies"] == [30.0, 120.0, 400.0]
            and report["local_step_latency"] == 30.0
            and report["level"] == "critical"
            and "立即就医" in report["spoken"]
            and report["wav_bytes"] > 1000
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        for proc in (health, tts):
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
