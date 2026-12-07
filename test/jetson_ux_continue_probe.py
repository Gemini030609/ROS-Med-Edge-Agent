"""Verify that a real Agent answer can be read further on demand."""

import json
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


OUTPUT = Path(__file__).with_name("jetson_ux_continue_result.json")


def post(path, data):
    request = Request("http://127.0.0.1:8080" + path,
                      data=json.dumps(data).encode(),
                      headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(request, timeout=6) as response:
        return response.status, json.load(response)


def main():
    rclpy.init()
    node = Node("ux_continue_probe")
    completions = []
    node.create_subscription(String, "/tts_playback_done",
                             lambda msg: completions.append(msg.data), 10)
    result = {"device": "192.168.0.100", "test": "continue safe detail after real Qwen turn"}
    client_id = "ux-continue-" + uuid4().hex[:8]
    try:
        _, control = post("/api/control/acquire", {"client_id": client_id})
        if not control.get("ok"):
            raise RuntimeError("Web control unavailable")
        status, payload = post("/api/speech/continue", {"client_id": client_id})
        result["continue_http_status"] = status
        result["continue_response"] = payload.get("status")
        deadline = time.monotonic() + 75
        while not completions and time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.2)
        result["playback_status"] = completions[-1] if completions else None
        result["passed"] = bool(status == 200 and payload.get("status") == "ok"
                                and result["playback_status"] == "done")
    except HTTPError as exc:
        result["error"] = f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:200]}"
        result["passed"] = False
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["passed"] = False
    finally:
        try:
            post("/api/control/release", {"client_id": client_id})
        except Exception:
            pass
        node.destroy_node()
        rclpy.try_shutdown()
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("JETSON_UX_CONTINUE=" + json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
