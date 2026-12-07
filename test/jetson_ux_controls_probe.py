"""Exercise Web control, real CSI preview, and interruptible Jetson TTS."""

import base64
import json
from pathlib import Path
import subprocess
import time
from urllib.request import Request, urlopen
from uuid import uuid4

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


OUTPUT = Path(__file__).with_name("jetson_ux_controls_result.json")


def post(path, data):
    request = Request("http://127.0.0.1:8080" + path,
                      data=json.dumps(data).encode(),
                      headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(request, timeout=6) as response:
        return json.load(response)


def paplay_running():
    return subprocess.run(["pgrep", "-x", "paplay"],
                          stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, check=False).returncode == 0


def main():
    result = {"device": "192.168.0.100", "test": "Web controlled CSI preview and TTS stop/resume"}
    rclpy.init()
    node = Node("ux_controls_probe")
    previews = []
    done = []
    turn_done = []
    node.create_subscription(String, "/capture_preview",
                             lambda msg: previews.append(json.loads(msg.data)), 2)
    node.create_subscription(String, "/tts_playback_done",
                             lambda msg: done.append(msg.data), 10)
    node.create_subscription(String, "/tts_turn_playback_done",
                             lambda msg: turn_done.append(json.loads(msg.data)), 10)
    speech = node.create_publisher(String, "/tts_sentence_input", 20)
    client_id = None
    try:
        client_id = "ux-probe-" + uuid4().hex[:8]
        control = post("/api/control/acquire", {"client_id": client_id})
        if not control.get("ok"):
            raise RuntimeError("Web control acquisition failed")
        # The CSI pipeline and ROS discovery may still be warming up when the
        # Web page first becomes reachable. Retry the actual preview request.
        preview = {}
        for _ in range(5):
            previews.clear()
            post("/api/capture/preview", {"client_id": client_id, "body_part": "面部"})
            deadline = time.monotonic() + 6
            while not previews and time.monotonic() < deadline:
                rclpy.spin_once(node, timeout_sec=0.2)
            preview = previews[-1] if previews else {}
            if preview.get("status") == "ok":
                break
            time.sleep(1)
        result["preview"] = {
            "status": preview.get("status"), "usable": preview.get("usable"),
            "message": preview.get("message"),
            "hint": preview.get("hint"),
            "sharpness_score": preview.get("sharpness_score"),
            "brightness_score": preview.get("brightness_score"),
            "jpeg_bytes": len(base64.b64decode(preview.get("image") or "")),
            "path_exposed": "path" in preview,
        }
        if result["preview"]["status"] != "ok" or not result["preview"]["jpeg_bytes"]:
            raise RuntimeError("CSI preview did not return an image")

        deadline = time.monotonic() + 12
        while speech.get_subscription_count() == 0 and time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.2)
        if speech.get_subscription_count() == 0:
            raise RuntimeError("TTS sentence subscriber was not discovered")
        first_id = uuid4().hex
        speech.publish(String(data="__STREAM_START__:" + first_id))
        speech.publish(String(data="这是一段用于测试停止朗读的较长语音。" * 18))
        speech.publish(String(data="__STREAM_END__:" + first_id))
        started = time.monotonic()
        while not paplay_running() and time.monotonic() - started < 18:
            rclpy.spin_once(node, timeout_sec=0.2)
        result["active_paplay_observed"] = paplay_running()
        post("/api/speech/stop", {"client_id": client_id})
        deadline = time.monotonic() + 8
        while not any(item.get("turn_id") == first_id for item in turn_done) and time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.2)
        stopped = [item for item in turn_done if item.get("turn_id") == first_id]
        result["stop_status"] = stopped[-1].get("status") if stopped else None
        result["paplay_after_stop"] = paplay_running()

        second_id = uuid4().hex
        speech.publish(String(data="__STREAM_START__:" + second_id))
        speech.publish(String(data="朗读已经恢复。"))
        speech.publish(String(data="__STREAM_END__:" + second_id))
        deadline = time.monotonic() + 25
        while not any(item.get("turn_id") == second_id for item in turn_done) and time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.2)
        resumed = [item for item in turn_done if item.get("turn_id") == second_id]
        result["resume_status"] = resumed[-1].get("status") if resumed else None
        result["passed"] = bool(
            result["active_paplay_observed"] and result["stop_status"] == "stopped"
            and not result["paplay_after_stop"]
            and result["resume_status"] == "done"
            and result["preview"]["status"] == "ok"
            and not result["preview"]["path_exposed"])
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["passed"] = False
    finally:
        if client_id:
            try:
                post("/api/control/release", {"client_id": client_id})
            except Exception:
                pass
        node.destroy_node()
        rclpy.try_shutdown()
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("JETSON_UX=" + json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
