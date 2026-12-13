"""Display cards go only to a live display bound to the same scene."""

from __future__ import annotations

import json
import os
import subprocess
import time

import rclpy
from rclpy.node import Node
from std_msgs.msg import String


def main() -> int:
    os.environ["ROS_DOMAIN_ID"] = "225"
    workspace = os.environ.get("MED_AGENT_WS", os.path.expanduser("~/Desktop/med-agent_ws"))
    home = "/tmp/patent-display-scope-home"
    os.makedirs(home, exist_ok=True)
    env = os.environ.copy()
    env.update({"ROS_HOME": home, "MED_AGENT_WS": workspace, "ROS_DOMAIN_ID": "225"})
    agent = subprocess.Popen(
        [workspace + "/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node", "--ros-args",
         "-p", "rag_enabled:=false", "-p", "power_apply:=false",
         "-p", "associated_device_ttl_sec:=1.2"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Node("display_scope_probe")
    cards = []
    node.create_subscription(String, "/display_card", lambda msg: cards.append(msg.data), 10)
    register = node.create_publisher(String, "/device_register", 10)
    heartbeat = node.create_publisher(String, "/device_heartbeat", 10)
    speech = node.create_publisher(String, "/asr_result", 10)

    def publish_registers() -> None:
        for payload in (
            {"id": "living-display", "type": "display", "scene": "home_care", "capabilities": ["display"]},
            {"id": "clinic-display", "type": "display", "scene": "clinic", "capabilities": ["display"]},
        ):
            register.publish(String(data=json.dumps(payload, ensure_ascii=False)))

    def wait_cards(count: int) -> None:
        deadline = time.time() + 8
        while time.time() < deadline and len(cards) < count:
            rclpy.spin_once(node, timeout_sec=0.1)

    try:
        deadline = time.time() + 2
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
        for _ in range(4):
            publish_registers()
            rclpy.spin_once(node, timeout_sec=0.05)
        time.sleep(0.4)
        speech.publish(String(data="我胸口胸痛"))
        wait_cards(1)
        time.sleep(1.6)
        speech.publish(String(data="我胸口胸痛"))
        wait_cards(2)
        heartbeat.publish(String(data=json.dumps({"id": "living-display"}, ensure_ascii=False)))
        time.sleep(0.4)
        speech.publish(String(data="我胸口胸痛"))
        wait_cards(3)
        parsed = [json.loads(item) for item in cards[:3]]
        report = {
            "scenes": [item.get("scene") for item in parsed],
            "targets": [item.get("targets") for item in parsed],
            "titles": [item.get("title") for item in parsed],
        }
        ok = (
            len(parsed) == 3
            and report["scenes"] == ["home_care", "home_care", "home_care"]
            and report["titles"] == ["紧急引导", "紧急引导", "紧急引导"]
            and report["targets"][0] == ["living-display"]
            and report["targets"][1] == []
            and report["targets"][2] == ["living-display"]
            and all("clinic-display" not in (item or []) for item in report["targets"])
        )
        report["status"] = "passed" if ok else "failed"
        print(json.dumps(report, ensure_ascii=False))
        return 0 if ok else 1
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()


if __name__ == "__main__":
    raise SystemExit(main())
