"""Exercise the C++ ASR state machine through actual ROS topics on Jetson."""

import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


ROOT = Path(__file__).resolve().parents[1]
COMMAND = "提醒我喝水"


def main():
    env = dict(os.environ, ROS_DOMAIN_ID="221")
    os.environ["ROS_DOMAIN_ID"] = "221"
    rclpy.init()
    node = Node("voice_followup_probe")
    events = {"asr": [], "state": []}
    node.create_subscription(String, "/asr_result", lambda m: events["asr"].append(m.data), 10)
    node.create_subscription(
        String, "/voice_interaction_state",
        lambda m: events["state"].append(json.loads(m.data)), 10)
    task_pub = node.create_publisher(String, "/voice_task_done", 10)
    playback_pub = node.create_publisher(String, "/tts_turn_playback_done", 10)
    mic_pub = node.create_publisher(String, "/microphone_control", 10)
    binary = ROOT / "install/med_agent_cpp/lib/med_agent_cpp/asr_cpp_node"
    result = {"scope": "Jetson C++ ASR and ROS state events; test_command bypasses microphone"}
    with tempfile.TemporaryDirectory(prefix="voice-followup-") as temp:
        log_path = Path(temp) / "asr.log"
        with log_path.open("w") as log:
            process = subprocess.Popen([
                str(binary), "--ros-args", "-p", f"test_command:={COMMAND}",
                "-p", "followup_window_sec:=2.0",
            ], env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline and not events["asr"]:
                    rclpy.spin_once(node, timeout_sec=0.1)
                    if process.poll() is not None:
                        break
                if events["asr"]:
                    event = {
                        "turn_id": "followup-probe-1",
                        "started_at": time.monotonic(),
                        "input_text": COMMAND,
                        "tts_expected": True,
                    }
                    for _ in range(5):
                        task_pub.publish(String(data=json.dumps(event)))
                        rclpy.spin_once(node, timeout_sec=0.1)
                    playback_pub.publish(String(data=json.dumps({
                        "turn_id": event["turn_id"], "status": "done"})))
                    deadline = time.monotonic() + 6
                    while time.monotonic() < deadline:
                        rclpy.spin_once(node, timeout_sec=0.1)
                        phases = [x["phase"] for x in events["state"]]
                        if "followup" in phases and phases[-1] == "idle":
                            break
                    mic_pub.publish(String(data="mute"))
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        rclpy.spin_once(node, timeout_sec=0.1)
                        if events["state"] and events["state"][-1]["phase"] == "muted":
                            break
                    mic_pub.publish(String(data="unmute"))
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        rclpy.spin_once(node, timeout_sec=0.1)
                        if ("muted" in [x["phase"] for x in events["state"]]
                                and events["state"][-1]["phase"] == "idle"):
                            break
                result.update({
                    "asr": events["asr"],
                    "state_events": events["state"],
                    "process_exit_code": process.poll(),
                    "log_tail": log_path.read_text(errors="replace")[-1200:],
                })
                phases = [x["phase"] for x in events["state"]]
                result["passed"] = (events["asr"] == [COMMAND]
                                    and "processing" in phases
                                    and "followup" in phases
                                    and "muted" in phases
                                    and phases[-1] == "idle")
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=5)
    node.destroy_node()
    rclpy.try_shutdown()
    output = ROOT / "test/jetson_voice_followup_ros_result.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
