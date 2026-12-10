#!/usr/bin/env python3
"""One Jetson session: medication shield, timeline, and privacy hard gate."""
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import String

ROOT = Path(os.environ.get("MED_AGENT_WS", Path.home() / "Desktop/med-agent_ws"))
BIN = ROOT / "install/med_agent_cpp/lib/med_agent_cpp"
RULES = ROOT / "src/med_agent/config/medication_safety_rules.json"


class Watch(Node):
    def __init__(self):
        super().__init__("patent_flow_watch")
        self.med = []
        self.timelines = []
        self.routes = []
        self.traces = []
        self.texts = []
        self.create_subscription(String, "/medication_safety_decision",
                                 lambda m: self.med.append(m.data), 10)
        self.create_subscription(String, "/health_event_timeline",
                                 lambda m: self.timelines.append(m.data), 20)
        self.create_subscription(String, "/edge_route_decision",
                                 lambda m: self.routes.append(m.data), 10)
        self.create_subscription(String, "/text_response",
                                 lambda m: self.texts.append(m.data), 10)
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                         durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.create_subscription(String, "/continuity_trace",
                                 lambda m: self.traces.append(m.data), qos)
        self.med_pub = self.create_publisher(String, "/medication_safety_request", 10)
        self.event_pub = self.create_publisher(String, "/health_event_input", 10)
        self.asr_pub = self.create_publisher(String, "/asr_result", 10)

    def send(self, pub, payload):
        pub.publish(String(data=json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload))
        rclpy.spin_once(self, timeout_sec=0.05)


def main():
    home = Path("/tmp/patent-flow-home")
    home.mkdir(exist_ok=True)
    env = os.environ.copy()
    env["ROS_HOME"] = str(home)
    env["MED_AGENT_WS"] = str(ROOT)
    procs = [
        subprocess.Popen([
            str(BIN / "health_runtime_cpp_node"), "--ros-args",
            "-p", f"rules_path:={RULES}",
            "-p", f"audit_log_path:={home / 'audit.jsonl'}",
        ], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True),
        subprocess.Popen([
            str(BIN / "agent_cpp_node"), "--ros-args",
            "-p", "network_quality:=excellent",
        ], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True),
    ]
    result = {}
    rclpy.init()
    node = Watch()
    try:
        time.sleep(2)
        node.send(node.med_pub, {
            "drug": "布洛芬", "dose_mg": 600, "frequency_per_day": 3,
            "patient": {"current_medications": ["阿司匹林"], "conditions": ["胃溃疡"]},
        })
        now_ms = time.time() * 1000.0
        for modality, offset in (("voice", 0.0), ("vital", 1000.0), ("image", -500.0)):
            node.send(node.event_pub, {
                "modality": modality, "local_ts": now_ms, "timestamp_unit": "ms",
                "clock_offset_ms": offset, "device_id": "probe", "payload": {"source": modality},
            })
        deadline = time.time() + 8
        while time.time() < deadline and not (node.med and node.timelines):
            rclpy.spin_once(node, timeout_sec=0.1)
        node.send(node.asr_pub, "我叫张三，手机13812345678，请总结血压140/90并对比分析")
        deadline = time.time() + 90
        while time.time() < deadline and not node.texts:
            rclpy.spin_once(node, timeout_sec=0.2)
        deadline = time.time() + 3
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        med = json.loads(node.med[-1]) if node.med else {}
        modalities = []
        if node.timelines:
            modalities = json.loads(node.timelines[-1]).get("context_packet", {}).get("modalities", [])
        route = json.loads(node.routes[-1]) if node.routes else {}
        trace = json.loads(node.traces[-1]) if node.traces else {}
        result = {
            "medication_blocked": med.get("allowed") is False and med.get("audited") is True,
            "medication_rules": sorted({item.get("rule") for item in med.get("violations", [])}),
            "timeline_modalities": sorted(modalities),
            "route_target": route.get("target"),
            "route_privacy": route.get("privacy"),
            "route_reason": route.get("reason"),
            "semantic": trace.get("semantic_checkpoint", {}).get("entities_generalized", []),
            "device": trace.get("device", {}).get("id"),
            "display_chars": len(node.texts[-1]) if node.texts else 0,
            "audit_bytes": (home / "audit.jsonl").stat().st_size if (home / "audit.jsonl").exists() else 0,
        }
        result["passed"] = bool(
            result["medication_blocked"]
            and {"dose_single_over_limit", "dose_daily_over_limit", "drug_interaction", "contraindication"}
            <= set(result["medication_rules"])
            and {"voice", "vital", "image"} <= set(result["timeline_modalities"])
            and result["route_target"] == "local"
            and result["route_privacy"] == "critical"
            and result["display_chars"] > 0
            and result["audit_bytes"] > 0
        )
    finally:
        node.destroy_node()
        rclpy.shutdown()
        for proc in procs:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result.get("passed") else 1)


if __name__ == "__main__":
    main()
