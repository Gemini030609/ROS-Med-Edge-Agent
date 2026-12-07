"""Run the deterministic health modules through their ROS 2 adapter on Jetson."""

from __future__ import annotations

import getpass
import io
import shlex
import tarfile
import textwrap
import time
from pathlib import Path

import paramiko


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src/med_agent"
REMOTE = "/tmp/med-agent-health-runtime-eval"


def make_archive() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for folder in ("med_agent", "utils", "config"):
            for path in (PACKAGE / folder).rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts and path.suffix in (".py", ".json", ".yaml"):
                    info = tar.gettarinfo(path, arcname=str(path.relative_to(PACKAGE)).replace("\\", "/"))
                    info.mtime = 0
                    with path.open("rb") as source:
                        tar.addfile(info, source)
        runner = textwrap.dedent('''
            import json, time, rclpy
            from rclpy.node import Node
            from std_msgs.msg import String

            class Probe(Node):
                def __init__(self):
                    super().__init__("health_runtime_probe")
                    self.received = {}
                    for topic, key in [
                        ("/medication_safety_decision", "medication"),
                        ("/proactive_health_alert", "alert"),
                        ("/health_event_timeline", "timeline"),
                        ("/cascade_verify_result", "cascade"),
                    ]:
                        self.create_subscription(String, topic, lambda m, k=key: self.received.__setitem__(k, json.loads(m.data)), 10)
                    self.pubs = {
                        "/medication_safety_request": self.create_publisher(String, "/medication_safety_request", 10),
                        "/vital_sample": self.create_publisher(String, "/vital_sample", 30),
                        "/health_event_input": self.create_publisher(String, "/health_event_input", 30),
                        "/cascade_verify_request": self.create_publisher(String, "/cascade_verify_request", 10),
                    }
                def send(self, topic, value):
                    self.pubs[topic].publish(String(data=json.dumps(value, ensure_ascii=False)))

            rclpy.init()
            n = Probe()
            time.sleep(1.0)
            n.send("/medication_safety_request", {"drug":"布洛芬", "dose_mg":600, "frequency_per_day":3, "patient":{"current_medications":["阿司匹林"], "conditions":["胃溃疡"]}})
            for i in range(24):
                n.send("/vital_sample", {"metric":"sbp", "ts":time.time()+i, "value":120.0})
            n.send("/vital_sample", {"metric":"sbp", "ts":time.time()+30, "value":180.0})
            now = time.time()
            for modality, offset in (("voice", 0.0), ("vital", 1000.0), ("image", -500.0)):
                n.send("/health_event_input", {"modality":modality, "local_ts":now, "clock_offset_ms":offset, "device_id":"jetson", "payload":{"source":modality}})
            n.send("/cascade_verify_request", {"text":"布洛芬 400mg，每日 2 次", "confidence":0.95, "evidence":["布洛芬 400mg，每日 2 次"]})
            deadline = time.time() + 12
            while time.time() < deadline and len(n.received) < 4:
                rclpy.spin_once(n, timeout_sec=0.2)
            print(json.dumps({"received":n.received, "keys":sorted(n.received)}, ensure_ascii=False))
            medication = n.received.get("medication", {})
            rules = {item.get("rule") for item in medication.get("violations", [])}
            required = {"dose_single_over_limit", "dose_daily_over_limit", "drug_interaction", "contraindication"}
            if medication.get("allowed") is not False or not medication.get("audited") or not required <= rules:
                raise SystemExit("medication safety ROS assertion failed")
            n.destroy_node(); rclpy.try_shutdown()
        ''').encode()
        info = tarfile.TarInfo("probe.py"); info.size = len(runner); info.mtime = 0
        tar.addfile(info, io.BytesIO(runner))
    return buf.getvalue()


def main() -> int:
    password = __import__("os").environ.get("MED_AGENT_JETSON_PASSWORD") or getpass.getpass("Jetson password: ")
    client = paramiko.SSHClient(); client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password, timeout=10)
    try:
        sftp = client.open_sftp()
        sftp.mkdir(REMOTE) if False else None
        with sftp.open(f"{REMOTE}.tar.gz", "wb") as f: f.write(make_archive())
        sftp.close()
        command = (
            f"rm -rf {shlex.quote(REMOTE)}; mkdir -p {shlex.quote(REMOTE)}; "
            f"tar -xzf {shlex.quote(REMOTE)}.tar.gz -C {shlex.quote(REMOTE)}; "
            "source /opt/ros/humble/setup.bash; source ~/Desktop/med-agent_ws/install/setup.bash; "
            f"export ROS_DOMAIN_ID=190 ROS_HOME={REMOTE}/.ros PYTHONPATH={REMOTE}:$PYTHONPATH; "
            f"cd {REMOTE}; python -m med_agent.health_runtime_node >node.log 2>&1 & pid=$!; "
            "sleep 2; python probe.py; code=$?; kill $pid 2>/dev/null || true; exit $code"
        )
        _, out, err = client.exec_command(f"bash -lc {shlex.quote(command)}", timeout=40)
        output = out.read().decode("utf-8", errors="replace")
        print(output, end="")
        print(err.read().decode("utf-8", errors="replace"), end="")
        result_path = ROOT / "test" / "jetson_health_runtime_result.json"
        try:
            import json
            result_path.write_text(output.strip() + "\n", encoding="utf-8")
        except (OSError, ValueError):
            pass
        return out.channel.recv_exit_status()
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
