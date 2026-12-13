"""ROS runtime adapter for the patent's deterministic health modules.

Topics are JSON strings so the adapter works with the existing minimal ROS
interfaces and remains easy to exercise from a shell or another node.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from std_msgs.msg import String

from utils.cascade_router import Answer, AnswerVerifier
from utils.health_event_timeline import HealthEventTimeline, ModalityEvent
from utils.medication_safety_guard import MedicationSafetyGuard
from utils.proactive_health_monitor import ProactiveHealthMonitor
from utils.vital_daemon.normalizer import VitalNormalizer


class HealthRuntimeNode(Node):
    def __init__(self):
        super().__init__("health_runtime_node")
        ros_home = os.environ.get("ROS_HOME", os.path.expanduser("~/.ros"))
        audit = os.path.join(ros_home, "med_agent_runtime", "medication_safety_audit.jsonl")
        self.guard = MedicationSafetyGuard(audit_log_path=audit, logger=self.get_logger())
        self.channel_pubs = {
            channel: self.create_publisher(String, f"/health_alert_{channel}", 10)
            for channel in ("local_voice", "family_push", "emergency_contact")
        }
        self.voice_pub = self.create_publisher(String, "/tts_text_input", 10)
        self.alert_webhooks = {
            "family_push": os.environ.get("MED_AGENT_FAMILY_ALERT_WEBHOOK", ""),
            "emergency_contact": os.environ.get("MED_AGENT_EMERGENCY_ALERT_WEBHOOK", ""),
        }
        self.channel_handlers = {
                channel: (lambda event, channel=channel: self._publish_alert_channel(channel, event))
                for channel in self.channel_pubs
            }
        self.monitors = {}
        self.normalizer = VitalNormalizer()
        self.timeline = HealthEventTimeline()
        self.verifier = AnswerVerifier()
        self._events = []
        self._event_sequence = 0

        self.create_subscription(String, "/medication_safety_request", self._on_medication, 10)
        self.create_subscription(String, "/vital_sample", self._on_vital, 30)
        self.create_subscription(String, "/vital_sign_raw", self._on_raw_vital, 30)
        self.create_subscription(String, "/asr_result", self._on_asr_event, 10)
        self.create_subscription(String, "/vision_analysis_result", self._on_vision_event, 10)
        self.create_subscription(String, "/health_event_input", self._on_event, 30)
        self.create_subscription(String, "/cascade_verify_request", self._on_verify, 10)
        self.decision_pub = self.create_publisher(String, "/medication_safety_decision", 10)
        self.alert_pub = self.create_publisher(String, "/proactive_health_alert", 10)
        self.timeline_pub = self.create_publisher(String, "/health_event_timeline", 10)
        self.verify_pub = self.create_publisher(String, "/cascade_verify_result", 10)
        self.get_logger().info("Health runtime modules ready: safety/proactive/timeline/cascade")

    def _publish(self, publisher, payload):
        publisher.publish(String(data=json.dumps(payload, ensure_ascii=False, default=str)))

    def _on_medication(self, msg):
        try:
            request = json.loads(msg.data)
            decision = self.guard.review(request)
            self._publish(self.decision_pub, decision.to_dict())
        except Exception as exc:
            self._publish(self.decision_pub, {"allowed": False, "error": str(exc)})

    def _on_vital(self, msg):
        try:
            data = json.loads(msg.data)
            metric = str(data.get("metric", "sbp"))
            timestamp = float(data.get("ts", time.time()))
            value = float(data["value"])
            self._feed_metric(metric, timestamp, value)
            self._record_event({
                "modality": "vital", "local_ts": timestamp, "timestamp_unit": "s",
                "device_id": str(data.get("device_id", "vital_sample")),
                "payload": {"metric": metric, "value": value},
            })
        except Exception as exc:
            self.get_logger().error(f"vital sample rejected: {exc}")

    def _feed_metric(self, metric, timestamp, value):
        if metric not in self.monitors:
            self.monitors[metric] = ProactiveHealthMonitor(
                metric=metric, channel_handlers=self.channel_handlers)
        event = self.monitors[metric].feed(timestamp, value)
        if event:
            self._publish(self.alert_pub, event.to_dict())

    def _on_raw_vital(self, msg):
        try:
            record, error = self.normalizer.normalize(json.loads(msg.data))
            if error:
                raise ValueError(error)
            ts_text = str(record["timestamp"]).replace("Z", "+00:00")
            timestamp = datetime.fromisoformat(ts_text).timestamp()
            value = record["metric_value"]
            metric_type = record["metric_type"]
            if metric_type == "blood_pressure":
                self._feed_metric("sbp", timestamp, float(value["systolic"]))
                self._feed_metric("dbp", timestamp, float(value["diastolic"]))
            elif metric_type == "blood_glucose":
                context = value.get("context", "random")
                metric = "glucose_fasting" if context == "fasting" else "glucose_postprandial" if context == "postprandial" else None
                if metric:
                    self._feed_metric(metric, timestamp, float(value["value"]))
            self._record_event({
                "modality": "vital", "local_ts": timestamp, "timestamp_unit": "s",
                "device_id": record.get("device_id") or record.get("source") or "vital_sensor",
                "payload": {"metric_type": metric_type, "metric_value": value},
            })
        except Exception as exc:
            self.get_logger().error(f"raw vital sample rejected: {exc}")

    def _on_asr_event(self, msg):
        text = (msg.data or "").strip()
        if not text or not re.search(
                r"健康|头晕|疼|痛|血压|血糖|心率|皮肤|药|不舒服|呼吸|发热|拍照|照片|检查|脉搏|体温", text):
            return
        self._record_event({
            "modality": "voice", "local_ts": time.time(), "timestamp_unit": "s",
            "device_id": "asr", "payload": {"text": text[:200]},
        })

    def _on_vision_event(self, msg):
        try:
            data = json.loads(msg.data)
            if (not isinstance(data, dict) or data.get("status") != "ok"
                    or data.get("image_usable") is not True or data.get("record_id") is None):
                return
            observed_ts = data.get("timestamp")
            if observed_ts is None:
                observed_ts = time.time()
                timestamp_unit = "s"
            else:
                try:
                    observed_ts = float(observed_ts)
                    timestamp_unit = "auto"
                except (TypeError, ValueError):
                    observed_ts = datetime.fromisoformat(
                        str(observed_ts).replace("Z", "+00:00")).timestamp()
                    timestamp_unit = "s"
            self._record_event({
                "modality": "image", "local_ts": observed_ts,
                "timestamp_unit": timestamp_unit,
                "device_id": "vision_bridge",
                "payload": {
                    "record_id": data["record_id"],
                    "body_part": str(data.get("body_part", ""))[:80],
                    "description": str(data.get("description", ""))[:240],
                    "risk_level": str(data.get("risk_level", "unassessed"))[:32],
                },
            })
        except Exception as exc:
            self.get_logger().error(f"vision event rejected: {exc}")

    def _on_alert(self, event):
        self.get_logger().info(f"proactive escalation channel reached: {event.level}")

    def _publish_alert_channel(self, channel, event):
        """Queue local speech or confirm remote webhook delivery."""
        payload = event.to_dict()
        payload["channel"] = channel
        self.channel_pubs[channel].publish(
            String(data=json.dumps(payload, ensure_ascii=False, default=str))
        )
        if channel == "local_voice":
            self.voice_pub.publish(String(data=f"健康提醒：{event.message}。请及时复测，必要时就医。"))
            return "queued"

        endpoint = self.alert_webhooks.get(channel, "")
        if not endpoint:
            self.get_logger().warn(f"health alert {channel} has no webhook configured")
            return "unconfigured"
        parsed = urlparse(endpoint)
        if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")):
            raise ValueError("health alert webhook must use HTTPS or loopback HTTP")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = Request(endpoint, data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=3) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(f"health alert webhook returned HTTP {response.status}")
        return "delivered"

    def _on_event(self, msg):
        try:
            self._record_event(json.loads(msg.data))
        except Exception as exc:
            self.get_logger().error(f"health event rejected: {exc}")

    def _record_event(self, data):
        if not isinstance(data, dict) or not isinstance(data.get("payload", {}), dict):
            raise ValueError("health event and payload must be objects")
        event = ModalityEvent(
            modality=str(data["modality"]), local_ts=float(data["local_ts"]),
            device_id=str(data.get("device_id", "unknown")), payload=data.get("payload", {}),
            clock_offset_ms=float(data.get("clock_offset_ms", 0.0)),
            event_id=str(data.get("event_id", f"ev-{self._event_sequence + 1}")),
            timestamp_unit=str(data.get("timestamp_unit", "auto")),
        )
        _ = event.corrected_ts
        self._event_sequence += 1
        self._events.append(event)
        self._events = self._events[-256:]
        grouped = self.timeline.aggregate(self._events)
        current = next(item for item in grouped if event in item.members)
        self._publish(self.timeline_pub, {
            "events": [item.to_dict() for item in grouped],
            "count": len(grouped),
            "context_packet": self.timeline.build_context_packet(current),
        })

    def _on_verify(self, msg):
        try:
            data = json.loads(msg.data)
            answer = Answer(
                text=str(data.get("text", "")), confidence=float(data.get("confidence", 0.0)),
                evidence=list(data.get("evidence", [])), source=str(data.get("source", "edge")),
            )
            self._publish(self.verify_pub, self.verifier.verify(answer).to_dict())
        except Exception as exc:
            self._publish(self.verify_pub, {"passed": False, "error": str(exc)})


def main(args=None):
    rclpy.init(args=args)
    node = HealthRuntimeNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
