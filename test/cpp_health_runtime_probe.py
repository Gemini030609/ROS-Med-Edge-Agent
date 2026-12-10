"""Black-box ROS probe for the deployed C++ health runtime node."""
import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


class Probe(Node):
    def __init__(self):
        super().__init__("cpp_health_runtime_probe")
        self.received = {}
        self.probe_id = "health-runtime-probe"
        self.alerts = []
        self.timelines = []
        for topic, key in (("/medication_safety_decision", "medication"),
                           ("/cascade_verify_result", "cascade")):
            self.create_subscription(
                String, topic,
                lambda msg, key=key: self._take(key, msg.data),
                10,
            )
        self.create_subscription(String, "/proactive_health_alert",
                                 lambda msg: self.alerts.append(json.loads(msg.data)), 10)
        self.create_subscription(String, "/health_event_timeline",
                                 lambda msg: self.timelines.append(json.loads(msg.data)), 30)
        self.pubs = {
            topic: self.create_publisher(String, topic, 10)
            for topic in ("/medication_safety_request", "/vital_sample",
                          "/health_event_input", "/cascade_verify_request")
        }

    def _take(self, key, raw):
        payload = json.loads(raw)
        if key == "cascade" and payload.get("probe_id") != self.probe_id:
            return
        self.received[key] = payload

    def send(self, topic, value):
        self.pubs[topic].publish(String(data=json.dumps(value, ensure_ascii=False)))
        # Let the DDS writer flush before the next synthetic event.  The probe
        # intentionally uses a separate process for the C++ node, so publishing
        # several samples back-to-back can otherwise make a volatile sample
        # appear to be lost during discovery on a slower Jetson.
        for _ in range(2):
            rclpy.spin_once(self, timeout_sec=0.05)


def main():
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    env = os.environ.copy()
    env.update({"ROS_DOMAIN_ID": os.environ.get("ROS_DOMAIN_ID", "91"),
                "ROS_HOME": "/tmp/med-agent-cpp-health-home",
                "MED_AGENT_WS": workspace})
    os.makedirs(env["ROS_HOME"], exist_ok=True)
    binary = os.path.join(workspace, "install/med_agent_cpp/lib/med_agent_cpp/health_runtime_cpp_node")
    process = subprocess.Popen(
        [binary, "--ros-args", "-p", "rules_path:=" + workspace + "/src/med_agent/config/medication_safety_rules.json",
         "-p", "audit_log_path:=" + env["ROS_HOME"] + "/audit.jsonl"], env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    rclpy.init(args=None)
    node = Probe()
    try:
        time.sleep(2)
        node.send("/medication_safety_request", {
            "drug": "布洛芬", "dose_mg": 600, "frequency_per_day": 3,
            "patient": {"current_medications": ["阿司匹林"], "conditions": ["胃溃疡"]},
        })
        for _ in range(24):
            node.send("/vital_sample", {"metric": "sbp", "ts": time.time(), "value": 120.0})
        node.send("/vital_sample", {"metric": "sbp", "ts": time.time(), "value": 180.0})
        now_ms = time.time() * 1000.0
        wanted = {"voice", "vital", "image"}

        def seen_modalities():
            found = set()
            for item in node.timelines:
                found.update(item.get("context_packet", {}).get("modalities", []))
            return found

        # Republish until every modality has been observed. A single burst can
        # lose a volatile sample while the C++ subscriber is still matching.
        modality_deadline = time.time() + 8
        while time.time() < modality_deadline and not wanted <= seen_modalities():
            for modality, offset in (("voice", 0.0), ("vital", 1000.0), ("image", -500.0)):
                node.send("/health_event_input", {
                    "modality": modality, "local_ts": now_ms, "timestamp_unit": "ms",
                    "clock_offset_ms": offset, "device_id": "probe", "payload": {"source": modality},
                })
            for _ in range(8):
                rclpy.spin_once(node, timeout_sec=0.05)
        node.send("/cascade_verify_request", {
            "probe_id": node.probe_id,
            "text": "布洛芬 400mg，每日 2 次。", "confidence": 0.95,
            "evidence": ["布洛芬 400mg，每日 2 次。"],
        })
        deadline = time.time() + 12
        while time.time() < deadline and not ({"medication", "cascade"} <= set(node.received)
                                               and node.alerts and node.timelines):
            rclpy.spin_once(node, timeout_sec=0.1)
        medication = node.received.get("medication", {})
        rules = {item.get("rule") for item in medication.get("violations", [])}
        required = {"dose_single_over_limit", "dose_daily_over_limit",
                    "drug_interaction", "contraindication"}
        assert medication.get("allowed") is False, medication
        assert medication.get("audited") is True, medication
        assert required <= rules, rules
        assert node.alerts[-1].get("level") == "critical", node.alerts[-1]
        modalities = set(node.timelines[-1].get("context_packet", {}).get("modalities", []))
        assert {"voice", "vital", "image"} <= modalities, modalities
        assert node.received["cascade"].get("passed") is True, node.received["cascade"]
        print(json.dumps({"status": "passed", "medication_rules": sorted(rules),
                          "alert_level": node.alerts[-1]["level"],
                          "timeline_modalities": sorted(modalities),
                          "cascade": node.received["cascade"]}, ensure_ascii=False))
    finally:
        node.destroy_node()
        rclpy.shutdown()
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == "__main__":
    main()
