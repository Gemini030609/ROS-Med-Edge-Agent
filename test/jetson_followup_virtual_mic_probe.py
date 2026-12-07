"""Feed a no-wake Piper WAV to the production C++ ASR during follow-up."""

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
WAV = ROOT / "test/jetson_tts_asr_sentence.wav"
SINK = "med_agent_followup_probe"


def command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=15).stdout.strip()


def main():
    info = command("pactl", "info")
    original_source = next(line.split(": ", 1)[1] for line in info.splitlines()
                           if line.startswith("Default Source: "))
    result = {"scope": "Jetson virtual microphone and production Vosk; no acoustic speaker echo"}
    module_id = None
    process = None
    node = None
    original_domain = os.environ.get("ROS_DOMAIN_ID")
    try:
        module_id = command("pactl", "load-module", "module-null-sink",
                            f"sink_name={SINK}", "rate=16000", "channels=1")
        command("pactl", "set-default-source", f"{SINK}.monitor")
        os.environ["ROS_DOMAIN_ID"] = "222"
        rclpy.init()
        node = Node("followup_virtual_mic_probe")
        asr = []
        phases = []
        node.create_subscription(String, "/asr_result", lambda m: asr.append(m.data), 10)
        node.create_subscription(String, "/voice_interaction_state",
                                 lambda m: phases.append(json.loads(m.data)["phase"]), 10)
        task_pub = node.create_publisher(String, "/voice_task_done", 10)
        playback_pub = node.create_publisher(String, "/tts_turn_playback_done", 10)
        env = os.environ.copy()
        with tempfile.TemporaryDirectory(prefix="followup-virtual-") as temp:
            log_path = Path(temp) / "asr.log"
            with log_path.open("w") as log:
                process = subprocess.Popen([
                    str(ROOT / "install/med_agent_cpp/lib/med_agent_cpp/asr_cpp_node"),
                    "--ros-args", "-p", "test_command:=测试首轮",
                    "-p", "followup_window_sec:=12.0",
                ], env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                deadline = time.monotonic() + 15
                while len(asr) < 1 and time.monotonic() < deadline:
                    rclpy.spin_once(node, timeout_sec=0.1)
                    if process.poll() is not None:
                        break
                if len(asr) == 1:
                    event = {"turn_id": "virtual-followup-1",
                             "started_at": time.monotonic(),
                             "input_text": asr[0], "tts_expected": False}
                    for _ in range(4):
                        task_pub.publish(String(data=json.dumps(event, ensure_ascii=False)))
                        rclpy.spin_once(node, timeout_sec=0.1)
                    if "followup" in phases:
                        command("paplay", f"--device={SINK}", str(WAV))
                        deadline = time.monotonic() + 12
                        while len(asr) < 2 and time.monotonic() < deadline:
                            rclpy.spin_once(node, timeout_sec=0.1)
                        if len(asr) >= 2:
                            failure = {"turn_id": "virtual-followup-error",
                                       "status": "error"}
                            playback_pub.publish(String(data=json.dumps(failure)))
                            for _ in range(5):
                                rclpy.spin_once(node, timeout_sec=0.1)
                            task_pub.publish(String(data=json.dumps({
                                "turn_id": failure["turn_id"],
                                "started_at": time.monotonic(),
                                "input_text": asr[1], "tts_expected": True,
                            }, ensure_ascii=False)))
                            deadline = time.monotonic() + 2
                            while time.monotonic() < deadline:
                                rclpy.spin_once(node, timeout_sec=0.1)
                                if phases and phases[-1] == "idle":
                                    break
                result.update({"asr": asr, "phases": phases,
                               "asr_log_tail": log_path.read_text(errors="replace")[-1600:]})
                result["passed"] = bool(len(asr) >= 2 and phases.count("followup") == 1
                                        and phases[-1] == "idle"
                                        and "playback_error" in result["asr_log_tail"])
    except Exception as exc:
        result.update({"passed": False, "error": f"{type(exc).__name__}: {exc}"})
    finally:
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        if node is not None:
            node.destroy_node()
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
    output = ROOT / "test/jetson_followup_virtual_mic_result.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    if not result["passed"] or not result["source_restored"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
