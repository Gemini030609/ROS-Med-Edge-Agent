"""Smoke-test the safe one-click full-profile launcher on Jetson."""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen

import rclpy
from rclpy.node import Node


ROOT = Path(__file__).resolve().parents[1]
RESULT = Path(__file__).with_name("jetson_one_click_full_profile_result.json")
LOG = Path(__file__).with_name("jetson_one_click_full_profile.log")
TURN_RESULT = Path(__file__).with_name("jetson_one_click_full_turn_result.json")
VISION_RESULT = Path(__file__).with_name("jetson_one_click_full_vision_result.json")
UX_CONTROL_RESULT = Path(__file__).with_name("jetson_ux_controls_result.json")
UX_CONTINUE_RESULT = Path(__file__).with_name("jetson_ux_continue_result.json")
EXPECTED_NODES = {
    "agent_node", "asr_node", "tts_node", "web_ui_node",
    "image_capture_node", "vision_bridge_node", "rag_manager_node",
    "health_runtime_node", "ota_client_node",
}


def port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def model_ids():
    with urlopen("http://127.0.0.1:9099/v1/models", timeout=5) as response:
        payload = json.load(response)
    return [str(item.get("id", "")) for item in payload.get("data", [])]


def stop_owned_model(pid_file, port=9099):
    """Stop only the model process created by this test run."""
    if not pid_file.is_file():
        return "no pid file"
    try:
        pid = int(pid_file.read_text(encoding="ascii").strip())
        command = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ")
    except (ValueError, OSError):
        return "model process already exited"
    if b"llama-server" not in command or f"--port {port}".encode() not in command:
        return "pid no longer belongs to this model service"
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return "model process already exited"
    for _ in range(60):
        if not port_open(port):
            return "stopped"
        time.sleep(0.25)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return "model process exited after graceful timeout"
    for _ in range(20):
        if not port_open(port):
            return "killed after graceful timeout"
        time.sleep(0.25)
    return "model port remained open"


def main():
    result = {
        "device": "192.168.0.100",
        "test": "one-click full profile startup, router, ROS graph and Web UI",
        "scope": "Isolated ROS domain and home; synthetic text, real local model and TTS playback; no physical microphone or clinical scoring",
    }
    if port_open(9099) or port_open(8080):
        raise SystemExit("Ports 9099 and 8080 must be free before this test")

    with tempfile.TemporaryDirectory(prefix="med-agent-one-click-") as home:
        model_pid_file = Path(home) / "llama-server.pid"
        env = {
            **os.environ,
            "ROS_HOME": home,
            "ROS_DOMAIN_ID": "227",
            "MED_AGENT_CPU_AFFINITY": "0",
            "LLAMA_PID_FILE": str(model_pid_file),
        }
        process = None
        node = None
        ros_started = False
        try:
            started = time.monotonic()
            with LOG.open("w", encoding="utf-8") as log:
                process = subprocess.Popen(
                    ["bash", str(ROOT / "scripts" / "check_and_start.sh"),
                     "--start", "--no-build", "--profile", "full"],
                    cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            deadline = started + 90
            while time.monotonic() < deadline and not port_open(9099):
                if process.poll() is not None:
                    raise RuntimeError(f"launcher exited early: {process.returncode}")
                time.sleep(0.5)
            if not port_open(9099):
                raise RuntimeError("model service did not start")

            result["model_ids"] = model_ids()
            result["router_models_present"] = all(
                any(name in model for model in result["model_ids"])
                for name in ("Qwen3.5-4B-UD-Q4_K_XL", "medgemma-vision")
            )
            if not result["router_models_present"]:
                raise RuntimeError("full profile did not start the dual-model router")

            os.environ["ROS_DOMAIN_ID"] = env["ROS_DOMAIN_ID"]
            os.environ["ROS_HOME"] = home
            rclpy.init()
            ros_started = True
            node = Node("one_click_full_profile_probe")
            deadline = time.monotonic() + 65
            seen = set()
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"launcher exited early: {process.returncode}")
                rclpy.spin_once(node, timeout_sec=0.2)
                seen.update(name.lstrip("/") for name in node.get_node_names())
                if EXPECTED_NODES.issubset(seen):
                    break
            result["nodes_seen"] = sorted(seen)
            result["missing_nodes"] = sorted(EXPECTED_NODES - seen)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    with urlopen("http://127.0.0.1:8080/", timeout=2) as response:
                        result["web_status"] = response.status
                    break
                except (URLError, TimeoutError):
                    if process.poll() is not None:
                        raise RuntimeError(
                            f"launcher exited early: {process.returncode}")
                    time.sleep(0.2)
            if result.get("web_status") != 200:
                raise RuntimeError("Web UI did not become ready")
            result["startup_ms"] = round((time.monotonic() - started) * 1000, 2)

            UX_CONTROL_RESULT.unlink(missing_ok=True)
            ux_probe = subprocess.run(
                [str(ROOT / "med-agent" / "bin" / "python"),
                 str(ROOT / "test" / "jetson_ux_controls_probe.py")],
                cwd=ROOT, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=85,
            )
            result["ux_controls"] = json.loads(UX_CONTROL_RESULT.read_text(
                encoding="utf-8")) if UX_CONTROL_RESULT.is_file() else {}
            if ux_probe.returncode or not result["ux_controls"].get("passed"):
                raise RuntimeError("CSI preview or interruptible TTS probe failed: "
                                   + (ux_probe.stdout + ux_probe.stderr)[-600:])

            TURN_RESULT.unlink(missing_ok=True)
            probe = subprocess.run(
                [
                    str(ROOT / "med-agent" / "bin" / "python"),
                    str(ROOT / "test" / "jetson_full_profile_turn_probe.py"),
                    "--expect", "local",
                    "--prompt", "请用四句话依次介绍睡眠卫生的定义、睡前习惯、睡眠环境和何时就医。",
                    "--response-timeout", "100",
                    "--discovery-timeout", "45",
                    "--wait-playback", "--playback-timeout", "75",
                    "--output", str(TURN_RESULT),
                ],
                cwd=ROOT, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=180,
            )
            result["turn_probe_exit_code"] = probe.returncode
            if probe.returncode != 0 or not TURN_RESULT.is_file():
                result["turn_probe_output"] = (
                    probe.stdout + probe.stderr)[-1500:]
                raise RuntimeError("one-click ROS text and speech turn failed")
            turn = json.loads(TURN_RESULT.read_text(encoding="utf-8"))
            result["turn"] = {
                key: turn.get(key) for key in (
                    "done", "answer_present", "backend_used", "speech_chunks",
                    "playback_status", "first_text_ms", "playback_done_ms",
                )
            }
            result["turn_passed"] = bool(
                turn.get("done") and turn.get("answer_present")
                and turn.get("backend_used") == "local"
                and turn.get("speech_chunks", 0) > 0
                and turn.get("playback_status") == "done"
            )
            if not result["turn_passed"]:
                raise RuntimeError("one-click turn lacked answer or completed playback")
            result["turn_complete_ms"] = round(
                (time.monotonic() - started) * 1000, 2)

            UX_CONTINUE_RESULT.unlink(missing_ok=True)
            continue_probe = subprocess.run(
                [str(ROOT / "med-agent" / "bin" / "python"),
                 str(ROOT / "test" / "jetson_ux_continue_probe.py")],
                cwd=ROOT, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=90,
            )
            result["ux_continue"] = json.loads(UX_CONTINUE_RESULT.read_text(
                encoding="utf-8")) if UX_CONTINUE_RESULT.is_file() else {}
            if continue_probe.returncode or not result["ux_continue"].get("passed"):
                raise RuntimeError("continue-reading probe failed: "
                                   + (continue_probe.stdout + continue_probe.stderr)[-600:])

            VISION_RESULT.unlink(missing_ok=True)
            vision_probe = subprocess.run(
                [
                    str(ROOT / "med-agent" / "bin" / "python"),
                    str(ROOT / "test" / "jetson_full_profile_vision_probe.py"),
                    "--output", str(VISION_RESULT),
                ],
                cwd=ROOT, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=190,
            )
            result["vision_probe_exit_code"] = vision_probe.returncode
            if vision_probe.returncode != 0 or not VISION_RESULT.is_file():
                result["vision_probe_output"] = (
                    vision_probe.stdout + vision_probe.stderr)[-1500:]
                raise RuntimeError("one-click ROS image and speech turn failed")
            vision = json.loads(VISION_RESULT.read_text(encoding="utf-8"))
            result["vision"] = {
                key: vision.get(key) for key in (
                    "analysis_status", "image_usable", "record_id",
                    "speech_received", "task_done", "playback_status",
                    "analysis_ms", "playback_done_ms",
                )
            }
            result["vision_passed"] = vision.get("passed") is True
            if not result["vision_passed"]:
                raise RuntimeError("one-click image turn lacked analysis or playback")
            result["vision_complete_ms"] = round(
                (time.monotonic() - started) * 1000, 2)
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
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
            result["launcher_exit_code"] = (
                process.poll() if process is not None else None)
            if port_open(9099):
                result["model_stop_status"] = stop_owned_model(model_pid_file)
            result["model_port_closed"] = not port_open(9099)
            result["web_port_closed"] = not port_open(8080)
            result["log_tail"] = "\n".join(
                LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-12:])

    result["passed"] = bool(
        result.get("router_models_present")
        and not result.get("missing_nodes")
        and result.get("web_status") == 200
        and result.get("turn_passed")
        and result.get("vision_passed")
        and result.get("ux_controls", {}).get("passed")
        and result.get("ux_continue", {}).get("passed")
        and result["model_port_closed"] and result["web_port_closed"]
        and "error" not in result
    )
    RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    print("ONE_CLICK_FULL=" + json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
