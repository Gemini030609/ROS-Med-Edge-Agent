#!/usr/bin/env python3
"""Deep idle stops a stand-in local brain, and the next utterance reloads it.

The production llama-server is not the target. The probe owns a sleep process
so the power policy can be observed without taking down the real model.
"""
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
BIN = ROOT / "install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
HOME = Path("/tmp/patent-power-home")


def alive(pid: int) -> bool:
    stat = Path(f"/proc/{pid}/stat")
    if not stat.exists():
        return False
    fields = stat.read_text().split()
    return len(fields) > 2 and fields[2] not in {"Z", "X"}


def main():
    HOME.mkdir(exist_ok=True)
    pid_path = HOME / "med_agent_runtime" / "local_brain.pid"
    if pid_path.exists():
        pid_path.unlink()
    brain = subprocess.Popen(["sleep", "180"])
    env = os.environ.copy()
    env["ROS_HOME"] = str(HOME)
    env["MED_AGENT_WS"] = str(ROOT)
    env["ROS_DOMAIN_ID"] = os.environ.get("ROS_DOMAIN_ID", "102")
    agent = subprocess.Popen([
        str(BIN), "--ros-args",
        "-p", "power_apply:=true",
        "-p", "power_idle_sec:=1.0",
        "-p", f"local_brain_pid:={brain.pid}",
        "-p", "local_brain_command:=sleep 180",
    ], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    rclpy.init()
    node = Node("power_watch")
    states = []
    qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                     durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(String, "/power_state", lambda m: states.append(m.data), qos)
    pub = node.create_publisher(String, "/asr_result", 10)
    result = {"original_pid": brain.pid}
    reloaded = 0
    try:
        deadline = time.time() + 8
        while time.time() < deadline and alive(brain.pid):
            rclpy.spin_once(node, timeout_sec=0.1)
        time.sleep(0.4)
        for _ in range(8):
            pub.publish(String(data="你好"))
            rclpy.spin_once(node, timeout_sec=0.1)
        deadline = time.time() + 6
        pid_path = HOME / "med_agent_runtime" / "local_brain.pid"
        while time.time() < deadline and not pid_path.exists():
            rclpy.spin_once(node, timeout_sec=0.1)
        if pid_path.exists():
            reloaded = int(pid_path.read_text().strip() or "0")
        phases = [json.loads(item).get("phase") for item in states]
        result.update({
            "original_stopped": not alive(brain.pid),
            "phases": phases,
            "reloaded_pid": reloaded,
            "reloaded_alive": alive(reloaded) if reloaded else False,
            "cloud_first": any(json.loads(item).get("cloud_first") is True for item in states),
            "monitor_slow": any(json.loads(item).get("monitor_interval_sec") == 30 for item in states),
        })
        result["passed"] = bool(
            result["original_stopped"] and result["reloaded_alive"] and reloaded != brain.pid
            and "deep_idle" in phases and "awake" in phases
            and result["cloud_first"] and result["monitor_slow"]
        )
    finally:
        node.destroy_node()
        rclpy.shutdown()
        for pid in (brain.pid, reloaded):
            if pid and alive(pid):
                os.kill(pid, signal.SIGTERM)
        if agent.poll() is None:
            os.killpg(agent.pid, signal.SIGTERM)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result.get("passed") else 1)


if __name__ == "__main__":
    main()
