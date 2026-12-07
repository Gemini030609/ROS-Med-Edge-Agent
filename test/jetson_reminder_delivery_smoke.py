"""Exercise the deployed reminder path from ROS input to a bound display."""

import json
import os
from pathlib import Path
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String
import socketio

from med_agent.agent_node import AgentNode
import med_agent.web_ui_node as web
from utils.reminder_store import ReminderStore


PROMPT = "提醒我晚上八点吃降压药"


def post_json(base, path, body):
    request = Request(
        base + path, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def get_json_status(base, path, headers=None):
    try:
        with urlopen(Request(base + path, headers=headers or {}), timeout=5) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, None


def spin_until(executor, predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        executor.spin_once(timeout_sec=0.05)
        if predicate():
            return True
    return False


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-reminder-ros-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=[
            "--ros-args", "-p", "rag_enabled:=false",
            "-p", "power_l2_enabled:=false",
            "-p", "long_memory_enabled:=true",
            "-p", "camera_enabled:=false",
        ])
        agent = AgentNode()
        web_node = web.WebUINode()
        web.web_ui_node = web_node
        web_node.bind_output_emit()
        observer = Node("reminder_delivery_observer")
        seen = {"text": [], "speech": [], "done": []}
        observer.create_subscription(
            String, "/text_response", lambda msg: seen["text"].append(msg.data), 10)
        observer.create_subscription(
            String, "/tts_sentence_input", lambda msg: seen["speech"].append(msg.data), 20)
        observer.create_subscription(
            String, "/task_done", lambda msg: seen["done"].append(msg.data), 10)
        publisher = observer.create_publisher(String, "/asr_result", 10)
        executor = SingleThreadedExecutor()
        for node in (agent, web_node, observer):
            executor.add_node(node)

        base = "http://127.0.0.1:18082"
        server = threading.Thread(target=lambda: web.socketio.run(
            web.app, host="127.0.0.1", port=18082,
            debug=False, allow_unsafe_werkzeug=True), daemon=True)
        server.start()
        client = socketio.Client()
        clinic_client = socketio.Client()
        unbound_client = socketio.Client()
        cards = []
        socket_events = []
        clinic_cards = []
        clinic_events = []
        unbound_events = []
        camera_events = {"home": [], "clinic": [], "unbound": []}
        bindings = {"home": [], "clinic": []}
        client.on("ui_push", lambda card: cards.append(card))
        client.on("device_bound", lambda data: bindings["home"].append(data))
        clinic_client.on("device_bound", lambda data: bindings["clinic"].append(data))
        clinic_client.on("ui_push", lambda card: clinic_cards.append(card))
        for other, sink in ((clinic_client, clinic_events),
                            (unbound_client, unbound_events)):
            other.on("new_message", lambda data, target=sink: target.append("message"))
            other.on("stream_chunk", lambda data, target=sink: target.append("chunk"))
            other.on("stream_end", lambda data=None, target=sink: target.append("end"))
        for other, label in ((client, "home"), (clinic_client, "clinic"),
                             (unbound_client, "unbound")):
            other.on("camera_frame", lambda data, target=label:
                     camera_events[target].append(data.get("image")))
        client.on("new_message", lambda message: socket_events.append({
            "event": "message", "type": message.get("type"),
            "text": message.get("text", ""),
        }))
        client.on("stream_chunk", lambda chunk: socket_events.append({
            "event": "chunk", "text": chunk.get("text", ""),
        }))
        client.on("stream_end", lambda: socket_events.append({"event": "end"}))
        try:
            for _ in range(50):
                try:
                    with urlopen(base + "/api/device/list", timeout=1):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Web UI did not start")
            registration = post_json(base, "/api/device/register", {
                "device_id": "reminder-home-display", "device_type": "kiosk",
                "scene": "home", "capabilities": ["display"],
            })
            clinic_registration = post_json(base, "/api/device/register", {
                "device_id": "reminder-clinic-display", "device_type": "kiosk",
                "scene": "clinic_kiosk", "capabilities": ["display"],
            })
            client.connect(base, transports=["polling"], wait_timeout=5)
            clinic_client.connect(base, transports=["polling"], wait_timeout=5)
            unbound_client.connect(base, transports=["polling"], wait_timeout=5)
            client.emit("device_bind", {
                "device_id": registration["device_id"],
                "binding_token": registration["binding_token"],
            })
            clinic_client.emit("device_bind", {
                "device_id": clinic_registration["device_id"],
                "binding_token": clinic_registration["binding_token"],
            })
            time.sleep(0.2)
            if not (bindings["home"] and bindings["home"][-1].get("ok")
                    and bindings["clinic"] and bindings["clinic"][-1].get("ok")):
                raise RuntimeError("display binding failed")
            for _ in range(10):
                executor.spin_once(timeout_sec=0.05)

            publisher.publish(String(data=PROMPT))
            if not spin_until(executor, lambda: bool(seen["done"] and cards)):
                raise RuntimeError("reminder response or display card timed out")
            for _ in range(10):
                executor.spin_once(timeout_sec=0.05)
            time.sleep(0.2)
            initial_socket_events = list(socket_events)
            home_headers = {"X-Device-ID": registration["device_id"],
                            "X-Device-Token": registration["binding_token"]}
            clinic_headers = {"X-Device-ID": clinic_registration["device_id"],
                              "X-Device-Token": clinic_registration["binding_token"]}
            history_access = {
                "home": get_json_status(base, "/api/history", home_headers)[0],
                "clinic": get_json_status(base, "/api/history", clinic_headers)[0],
                "unbound": get_json_status(base, "/api/history")[0],
            }
            analysis_access = {
                "home": get_json_status(base, "/api/analysis", home_headers)[0],
                "clinic": get_json_status(base, "/api/analysis", clinic_headers)[0],
                "unbound": get_json_status(base, "/api/analysis")[0],
            }
            web_node.emit_private("camera_frame", {"image": "synthetic"})
            time.sleep(0.1)

            wal = Path(temp) / "med_agent_runtime" / "reminder_wal.jsonl"
            first_events = [json.loads(line) for line in wal.read_text(encoding="utf-8").splitlines()]
            replayed = ReminderStore(str(wal.parent))
            queued = list(agent.agent._task_queue)
            memory_tasks = agent.long_memory._load_tasks()
            # Isolate the due check from the user's 20:00 task.
            due_time = time.localtime()
            due = agent.reminder_store.schedule(
                "测试定时提醒", due_time.tm_hour, due_time.tm_min)
            speech_before = len(seen["speech"])
            agent._check_reminders()
            agent._check_reminders()
            spin_until(executor, lambda: len(seen["speech"]) > speech_before, timeout=2)
            fired = ReminderStore(str(wal.parent))
            due_speech = [text for text in seen["speech"][speech_before:]
                          if "测试定时提醒" in text]
            reminder_cards = [card for card in cards if card.get("kind") == "reminder"]
            result = {
                "device": "192.168.0.100",
                "test": "ROS reminder WAL, speech topic and bound Socket.IO card",
                "prompt": PROMPT,
                "response": seen["text"][-1] if seen["text"] else "",
                "initial_speech": seen["speech"][:speech_before],
                "reminder_cards": reminder_cards,
                "card_kinds": [card.get("kind") for card in cards],
                "socket_events": initial_socket_events,
                "clinic_private_events": clinic_events,
                "unbound_private_events": unbound_events,
                "clinic_card_kinds": [card.get("kind") for card in clinic_cards],
                "history_access": history_access,
                "analysis_access": analysis_access,
                "camera_events": camera_events,
                "schedule_events": sum(event.get("op") == "schedule" for event in first_events),
                "queued_time": queued[0].get("time") if queued else None,
                "replayed_time": replayed.tasks[0].get("time") if replayed.tasks else None,
                "long_memory_task_count": len(memory_tasks),
                "invalid_long_memory_due_dates": [
                    task.get("due_date") for task in memory_tasks
                    if task.get("category") == "reminder"
                    and task.get("due_date") == "20:00"
                ],
                "due_speech_count": len(due_speech),
                "fired_after_restart": next(
                    (task.get("last_fired_date") for task in fired.tasks
                     if task.get("id") == due["id"]), None),
                "scope": "Synthetic ROS text and in-process display client; no microphone or physical screen",
            }
            result["passed"] = (
                result["schedule_events"] == 1
                and result["queued_time"] == result["replayed_time"] == "20:00"
                and not result["invalid_long_memory_due_dates"]
                and "已设置提醒" in result["response"]
                and any("已设置提醒" in text for text in result["initial_speech"])
                and len(reminder_cards) == 1
                and reminder_cards[0].get("time") == "20:00"
                and not any(card.get("kind") == "assistant" for card in cards)
                and not any(kind in ("assistant", "reminder")
                            for kind in result["clinic_card_kinds"])
                and not clinic_events and not unbound_events
                and history_access == {"home": 200, "clinic": 403, "unbound": 403}
                and analysis_access == {"home": 200, "clinic": 403, "unbound": 403}
                and camera_events == {"home": ["synthetic"], "clinic": [],
                                      "unbound": []}
                and sum(event.get("event") == "chunk" and "已设置提醒" in event.get("text", "")
                        for event in initial_socket_events) == 1
                and sum(event.get("event") == "end" for event in initial_socket_events) == 1
                and sum(event.get("event") == "message" and event.get("type") == "assistant"
                        for event in initial_socket_events) == 1
                and result["due_speech_count"] == 1
                and result["fired_after_restart"] == time.strftime("%Y-%m-%d")
            )
            Path(__file__).with_name("jetson_reminder_delivery_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("REMINDER_DELIVERY_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not result["passed"]:
                raise SystemExit(1)
        finally:
            if client.connected:
                client.disconnect()
            if clinic_client.connected:
                clinic_client.disconnect()
            if unbound_client.connected:
                unbound_client.disconnect()
            web.web_ui_node = None
            for node in (observer, web_node, agent):
                executor.remove_node(node)
                node.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
