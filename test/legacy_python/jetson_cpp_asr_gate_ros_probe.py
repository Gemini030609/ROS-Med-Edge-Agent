"""Exercise the launched C++ ASR gate with real ROS Agent and TTS nodes."""

import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

import rclpy
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode
from med_agent.tts_node import TTSNode


ROOT = Path(__file__).resolve().parents[1]
COMMAND = "提醒我喝水"


def main():
    os.environ["ROS_DOMAIN_ID"] = "219"
    with tempfile.TemporaryDirectory(prefix="cpp-asr-gate-") as runtime:
        os.environ["ROS_HOME"] = runtime
        rclpy.init(args=[
            "--ros-args", "-p", "rag_enabled:=false",
            "-p", "long_memory_enabled:=false",
            "-p", "power_l2_enabled:=false",
            "-p", "stream_enabled:=true",
        ])
        agent = AgentNode()
        tts = TTSNode()
        observer = Node("cpp_asr_gate_observer")
        events = {name: [] for name in ("asr", "text", "task", "voice_task",
                                              "playback", "turn_playback")}

        def watch(name):
            return lambda msg: events[name].append((time.monotonic(), msg.data))

        for topic, name in (
            ("/asr_result", "asr"), ("/text_response", "text"),
            ("/task_done", "task"), ("/voice_task_done", "voice_task"),
            ("/tts_playback_done", "playback"),
            ("/tts_turn_playback_done", "turn_playback"),
        ):
            observer.create_subscription(String, topic, watch(name), 20)
        executor = MultiThreadedExecutor(num_threads=4)
        for node in (agent, tts, observer):
            executor.add_node(node)
        binary = ROOT / "install/med_agent_cpp/lib/med_agent_cpp/asr_cpp_node"
        log_path = Path(runtime) / "asr_cpp_node.log"
        process = None
        result = {"device": "192.168.0.100", "command": COMMAND,
                  "scope": "C++ ASR test_command bypasses microphone recognition; Agent, ROS messages, Piper and playback are real"}
        try:
            for _ in range(10):
                executor.spin_once(timeout_sec=0.1)
            with log_path.open("w", encoding="utf-8") as output:
                started = time.monotonic()
                process = subprocess.Popen([
                    str(binary), "--ros-args", "-p", f"test_command:={COMMAND}"
                ], stdout=output, stderr=subprocess.STDOUT, env=os.environ.copy(),
                    start_new_session=True)
                deadline = started + 35
                while time.monotonic() < deadline:
                    executor.spin_once(timeout_sec=0.2)
                    if process.poll() is not None:
                        break
                    if events["turn_playback"] and "BACK TO SLEEP (playback_done)" in log_path.read_text(
                            encoding="utf-8", errors="replace"):
                        break
            log = log_path.read_text(encoding="utf-8", errors="replace")
            voice = json.loads(events["voice_task"][0][1]) if events["voice_task"] else {}
            playback = (json.loads(events["turn_playback"][0][1])
                        if events["turn_playback"] else {})
            task_ms = (round((events["task"][0][0] - started) * 1000, 2)
                       if events["task"] else None)
            playback_ms = (round((events["turn_playback"][0][0] - started) * 1000, 2)
                           if events["turn_playback"] else None)
            result.update({
                "asr_messages": [value for _, value in events["asr"]],
                "responses": [value for _, value in events["text"]],
                "task_done_ms": task_ms,
                "playback_done_ms": playback_ms,
                "voice_turn_id": voice.get("turn_id"),
                "tts_turn_id": playback.get("turn_id"),
                "tts_status": playback.get("status"),
                "cpp_wait_log": "waiting for matching TTS playback" in log,
                "cpp_playback_unlock_log": "BACK TO SLEEP (playback_done)" in log,
                "cpp_timeout_unlock_log": ("BACK TO SLEEP (playback_timeout)" in log
                                           or "BACK TO SLEEP (task_timeout)" in log),
            })
            result["passed"] = bool(
                result["asr_messages"] == [COMMAND] and result["responses"]
                and voice.get("turn_id") == playback.get("turn_id")
                and playback.get("status") == "done"
                and task_ms is not None and playback_ms is not None
                and playback_ms > task_ms
                and result["cpp_wait_log"] and result["cpp_playback_unlock_log"]
                and not result["cpp_timeout_unlock_log"])
        finally:
            if process is not None and process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
            for node in (observer, tts, agent):
                executor.remove_node(node)
                node.destroy_node()
            executor.shutdown(timeout_sec=5)
            rclpy.try_shutdown()
            Path(__file__).with_name("jetson_cpp_asr_gate_ros_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("CPP_ASR_GATE_RESULT=" + json.dumps(result, ensure_ascii=True))
        if not result["passed"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
