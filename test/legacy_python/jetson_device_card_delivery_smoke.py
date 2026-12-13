"""Exercise web device registration, heartbeat and scene-targeted Socket.IO cards."""

import json
import os
from pathlib import Path
import threading
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import rclpy
import socketio

import med_agent.web_ui_node as web


def cards(client):
    return client["cards"]


def post_json(base, path, body):
    request = Request(base + path, data=json.dumps(body).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-card-delivery-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=["--ros-args", "-p", "camera_enabled:=false"])
        node = web.WebUINode()
        web.web_ui_node = node
        node.bind_output_emit()
        base = "http://127.0.0.1:18081"
        server = threading.Thread(target=lambda: web.socketio.run(
            web.app, host="127.0.0.1", port=18081,
            debug=False, allow_unsafe_werkzeug=True), daemon=True)
        server.start()
        for _ in range(50):
            try:
                with urlopen(base + "/api/device/list", timeout=1):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("isolated Web UI server did not start")
        home_socket = {"client": socketio.Client(), "cards": [], "bindings": []}
        clinic_socket = {"client": socketio.Client(), "cards": [], "bindings": []}
        intruder_socket = {"client": socketio.Client(), "cards": [], "bindings": []}
        for connection in (home_socket, clinic_socket, intruder_socket):
            connection["client"].on("ui_push", lambda card, target=connection: target["cards"].append(card))
            connection["client"].on("device_bound", lambda result, target=connection: target["bindings"].append(result))
            connection["client"].connect(base, transports=["polling"], wait_timeout=5)
        try:
            def register(device_id, scene):
                return post_json(base, "/api/device/register", {
                    "device_id": device_id, "device_type": "kiosk",
                    "scene": scene, "capabilities": ["display"]})

            home = register("test-home-display", "home")
            clinic = register("test-clinic-display", "clinic")
            home_socket["client"].emit("device_bind", {
                "device_id": home["device_id"], "binding_token": home["binding_token"]})
            clinic_socket["client"].emit("device_bind", {
                "device_id": clinic["device_id"], "binding_token": clinic["binding_token"]})
            intruder_socket["client"].emit("device_bind", {"device_id": home["device_id"]})
            time.sleep(0.2)

            try:
                register("test-home-display", "home")
                duplicate_registration_rejected = False
            except HTTPError as exc:
                duplicate_registration_rejected = exc.code == 409

            heartbeat = post_json(base, "/api/device/heartbeat", {
                "device_id": home["device_id"], "binding_token": home["binding_token"]})
            control = post_json(base, "/api/control/acquire", {
                "client_id": "card-delivery-smoke"})
            if not control.get("ok"):
                raise RuntimeError("could not acquire isolated UI control")
            pushed = post_json(base, "/api/ui/push", {
                "client_id": control["client_id"], "scene": "home",
                "title": "家庭提醒", "body": "请记录本次血压"})
            card = pushed["card"]
            delivery = {key: pushed.get(key) for key in ("ok", "delivered", "targets", "card_kind")}
            time.sleep(0.2)
            home_cards = cards(home_socket)
            clinic_cards = cards(clinic_socket)

            clinic_replay = register("test-clinic-late", "clinic").get("last_card")
            home_replay = register("test-home-late", "home").get("last_card")
            result = {
                "device": "192.168.0.100",
                "test": "HTTP registry, controlled UI push and Socket.IO scene-targeted card delivery",
                "heartbeat_ok": heartbeat.get("ok") is True,
                "delivery": delivery,
                "home_card_count": len(home_cards),
                "clinic_card_count": len(clinic_cards),
                "intruder_card_count": len(cards(intruder_socket)),
                "intruder_bind_rejected": bool(intruder_socket["bindings"] and
                                               intruder_socket["bindings"][-1].get("ok") is False),
                "duplicate_registration_rejected": duplicate_registration_rejected,
                "late_home_replay": bool(home_replay),
                "late_clinic_replay": bool(clinic_replay),
                "scope": "In-process Flask and Socket.IO clients with the installed ROS WebUINode; no external display hardware",
            }
            result["passed"] = (
                result["heartbeat_ok"]
                and delivery["delivered"] == 1
                and delivery["targets"] == [home["device_id"]]
                and len(home_cards) == 1
                and home_cards[0].get("body") == card["body"]
                and not clinic_cards
                and not cards(intruder_socket)
                and result["intruder_bind_rejected"]
                and duplicate_registration_rejected
                and result["late_home_replay"]
                and not result["late_clinic_replay"]
            )
            Path(__file__).with_name("jetson_device_card_delivery_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print("DEVICE_CARD_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not result["passed"]:
                raise SystemExit(1)
        finally:
            home_socket["client"].disconnect()
            clinic_socket["client"].disconnect()
            intruder_socket["client"].disconnect()
            web.web_ui_node = None
            node.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
