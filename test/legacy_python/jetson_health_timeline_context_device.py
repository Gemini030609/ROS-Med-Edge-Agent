"""Exercise health timeline publication and AgentNode context wiring on Jetson."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from med_agent.agent_node import AgentNode
from med_agent.health_runtime_node import HealthRuntimeNode
from utils.cerebellum import FastLoopResult


def main():
    os.environ["MED_AGENT_OFFLINE_HOST"] = "http://127.0.0.1:19131"
    rclpy.init(args=[
        "--ros-args", "-p", "rag_enabled:=false",
        "-p", "long_memory_enabled:=false",
        "-p", "power_l2_enabled:=false",
        "-p", "stream_enabled:=false",
        "-p", "cascade_enabled:=false",
    ])
    runtime = agent = probe = executor = None
    result = {"device": "192.168.0.100",
              "test": "ROS health timeline to AgentNode cerebellum context",
              "scope": "Synthetic cross-device timestamps; no physical sensors or model generation"}
    try:
        runtime = HealthRuntimeNode()
        probe = Node("health_timeline_context_probe")
        received = []
        probe.create_subscription(
            String, "/health_event_timeline",
            lambda msg: received.append(json.loads(msg.data)), 10)
        publishers = {topic: probe.create_publisher(String, topic, 10) for topic in (
            "/asr_result", "/vital_sign_raw", "/vision_analysis_result", "/health_event_input")}
        executor = SingleThreadedExecutor()
        for node in (runtime, probe):
            executor.add_node(node)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.1)

        base = time.time()
        automatic = (
            ("/asr_result", String(data="我有点头晕，请看一下血压")),
            ("/vital_sign_raw", String(data=json.dumps({
                "type": "blood_pressure", "timestamp": datetime.fromtimestamp(base).isoformat(),
                "device_id": "cuff", "source": "home_sensor",
                "value": {"systolic": 150, "diastolic": 95},
            }))),
            ("/vision_analysis_result", String(data=json.dumps({
                "status": "ok", "image_usable": True, "record_id": 1,
                "timestamp": base - 1.0,
                "body_part": "面部", "description": "面色变化", "risk_level": "low",
            }, ensure_ascii=False))),
        )
        for topic, message in automatic:
            publishers[topic].publish(message)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.1)
            if received and set(received[-1]["context_packet"]["modalities"]) == {"voice", "vital", "image"}:
                break
        automatic_packet = received[-1]["context_packet"] if received else {}
        if set(automatic_packet.get("modalities", [])) != {"voice", "vital", "image"}:
            raise RuntimeError("automatic ROS input did not form a three-modality event")

        agent = AgentNode()
        executor.add_node(agent)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.1)

        base += 3600
        events = [
            {"event_id": "voice", "modality": "voice", "device_id": "microphone",
             "local_ts": base + 0.2, "clock_offset_ms": 200,
             "payload": {"text": "头晕"}},
            {"event_id": "vital", "modality": "vital", "device_id": "cuff",
             "local_ts": (base + 1) * 1000, "clock_offset_ms": 1000,
             "payload": {"sbp": 150}},
            {"event_id": "image", "modality": "image", "device_id": "camera",
             "local_ts": (base - 0.15) * 1000, "clock_offset_ms": -150,
             "payload": {"note": "面色变化"}},
        ]
        for event in events:
            publishers["/health_event_input"].publish(
                String(data=json.dumps(event, ensure_ascii=False)))
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            executor.spin_once(timeout_sec=0.1)
            if (received and received[-1]["count"] == 2
                    and any(len(group["members"]) == 3 and "voice" in
                            {member["event_id"] for member in group["members"]}
                            for group in received[-1]["events"])
                    and agent.cerebellum._health_packet_json
                    and set(json.loads(agent.cerebellum._health_packet_json)["modalities"])
                    == {"voice", "vital", "image"}):
                break
        packet = received[-1]["context_packet"] if received else {}
        manual_group = next((group for group in received[-1]["events"]
                             if any(member["event_id"] == "voice" for member in group["members"])), {}) if received else {}
        fast = FastLoopResult(handled=False, intent="health_report", agent_result={})
        prompt, _, _, _ = agent.cerebellum._build_context(
            "请总结最近的健康事件", fast, {"rag_top_k": 0})
        route = agent.cerebellum.decide_route(
            "请总结最近的健康事件", "health_report", [], prompt,
            {"network_quality": "excellent"})
        result.update({
            "received_publications": len(received),
            "cluster_count": received[-1]["count"] if received else 0,
            "automatic_modalities": automatic_packet.get("modalities", []),
            "automatic_member_count": automatic_packet.get("member_count", 0),
            "member_count": len(manual_group.get("members", [])),
            "modalities": packet.get("modalities", []),
            "corrected_range_ms": round(packet["window"][1] - packet["window"][0], 3) if packet else None,
            "agent_received_packet": bool(agent.cerebellum._health_packet_json),
            "context_in_prompt": "[近期多模态健康事件]" in prompt,
            "route_target": route.target,
            "cloud_allowed": route.allow_cloud,
        })
        result["passed"] = (result["automatic_member_count"] == 3
                            and result["member_count"] == 3
                            and result["cluster_count"] == 2
                            and result["corrected_range_ms"] <= 1
                            and result["agent_received_packet"]
                            and result["context_in_prompt"]
                            and result["route_target"] == "local"
                            and not result["cloud_allowed"])
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["passed"] = False
    finally:
        if executor:
            for node in (runtime, agent, probe):
                if node:
                    executor.remove_node(node)
        for node in (probe, agent, runtime):
            if node:
                node.destroy_node()
        if rclpy.ok():
            rclpy.try_shutdown()
    print("TIMELINE_CONTEXT_RESULT=" + json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
