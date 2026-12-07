"""Verify local TTS queueing and configured alert webhooks on Jetson ROS."""

import json
import os
from pathlib import Path
import tempfile
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import rclpy
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.health_runtime_node import HealthRuntimeNode
from utils.vital_daemon.daemon_node import VitalDaemonNode


class AlertReceiver(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length))
        self.received.append((self.path, payload))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-alert-") as temp:
        os.environ["ROS_HOME"] = temp
        server = ThreadingHTTPServer(("127.0.0.1", 0), AlertReceiver)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        os.environ["MED_AGENT_FAMILY_ALERT_WEBHOOK"] = base + "/family"
        os.environ["MED_AGENT_EMERGENCY_ALERT_WEBHOOK"] = base + "/emergency"
        rclpy.init()
        runtime = HealthRuntimeNode()
        daemon = VitalDaemonNode()
        observer = Node("health_delivery_smoke")
        seen = {"voice": [], "alert": [], "channels": []}
        observer.create_subscription(
            String, "/tts_text_input", lambda msg: seen["voice"].append(msg.data), 10)
        observer.create_subscription(
            String, "/proactive_health_alert",
            lambda msg: seen["alert"].append(json.loads(msg.data)), 10)
        for channel in ("local_voice", "family_push", "emergency_contact"):
            observer.create_subscription(
                String, f"/health_alert_{channel}",
                lambda msg: seen["channels"].append(json.loads(msg.data)), 10)
        publisher = observer.create_publisher(String, "/vital_sign_raw", 30)
        executor = MultiThreadedExecutor(num_threads=2)
        executor.add_node(runtime)
        executor.add_node(daemon)
        executor.add_node(observer)
        try:
            started = time.monotonic()
            while time.monotonic() - started < 1:
                executor.spin_once(timeout_sec=0.1)
            now = datetime.now()
            for index in range(24):
                publisher.publish(String(data=json.dumps({
                    "type": "blood_pressure",
                    "timestamp": (now + timedelta(seconds=index)).isoformat(),
                    "value": {"systolic": 120, "diastolic": 80},
                })))
                sample_deadline = time.monotonic() + 2
                while (time.monotonic() < sample_deadline
                       and len(daemon.store.query(metric_type="blood_pressure", limit=100)) < index + 1):
                    executor.spin_once(timeout_sec=0.05)
            publisher.publish(String(data=json.dumps({
                "type": "blood_pressure",
                "timestamp": (now + timedelta(seconds=24)).isoformat(),
                "value": {"systolic": 180, "diastolic": 80},
            })))
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline and (not seen["alert"] or not seen["voice"]
                    or len(AlertReceiver.received) < 2
                    or len(daemon.store.query(metric_type="blood_pressure", limit=100)) < 25):
                executor.spin_once(timeout_sec=0.1)
            alert = seen["alert"][-1] if seen["alert"] else {}
            statuses = {step["channel"]: step["status"]
                        for step in alert.get("escalation_steps", [])}
            result = {
                "device": "192.168.0.100",
                "test": "standard raw blood-pressure ROS input to critical alert, TTS queue and loopback webhooks",
                "input_topic": "/vital_sign_raw",
                "alert_level": alert.get("level"),
                "monitor_sample_counts": {
                    metric: len(monitor.samples) for metric, monitor in runtime.monitors.items()},
                "stored_blood_pressure_count": len(daemon.store.query(metric_type="blood_pressure", limit=100)),
                "delivery_statuses": statuses,
                "tts_message_received": bool(seen["voice"]),
                "tts_message_excerpt": seen["voice"][-1] if seen["voice"] else "",
                "channel_events": len(seen["channels"]),
                "webhook_paths": sorted(path for path, _ in AlertReceiver.received),
                "webhook_levels": [payload.get("level") for _, payload in AlertReceiver.received],
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                "scope": "Loopback HTTP receivers only; no real family or emergency-contact device delivery",
            }
            output = Path(__file__).with_name("jetson_health_delivery_result.json")
            output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("HEALTH_DELIVERY_RESULT=" + json.dumps(result, ensure_ascii=True))
            if not (result["alert_level"] == "critical"
                    and statuses == {"local_voice": "queued", "family_push": "delivered",
                                     "emergency_contact": "delivered"}
                    and result["tts_message_received"]
                    and result["monitor_sample_counts"] == {"sbp": 25, "dbp": 25}
                    and result["stored_blood_pressure_count"] == 25
                    and result["webhook_paths"] == ["/emergency", "/family"]
                    and result["webhook_levels"] == ["critical", "critical"]):
                raise SystemExit(1)
        finally:
            executor.remove_node(observer)
            executor.remove_node(daemon)
            executor.remove_node(runtime)
            observer.destroy_node()
            daemon.destroy_node()
            runtime.destroy_node()
            executor.shutdown(timeout_sec=3)
            rclpy.try_shutdown()
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=3)


if __name__ == "__main__":
    main()
