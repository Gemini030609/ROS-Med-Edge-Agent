"""Sync the display-binding fix and run its Socket.IO smoke test on Jetson."""

import getpass
from pathlib import Path
import shlex
import sys

import paramiko


ROOT = Path(__file__).resolve().parents[1]
REMOTE = "/home/jetson/Desktop/med-agent_ws"
FILES = (
    "src/med_agent/utils/device_registry.py",
    "src/med_agent/utils/cerebellum.py",
    "src/med_agent/utils/power_policy.py",
    "src/med_agent/med_agent/agent_node.py",
    "scripts/start_llama_server.sh",
    "src/med_agent/med_agent/web_ui_node.py",
    "src/med_agent/templates/index.html",
    "src/med_agent/templates/kiosk.html",
    "test/jetson_device_card_delivery_smoke.py",
    "test/test_device_binding.py",
    "test/test_cloud_client_failover.py",
    "test/test_cloud_transport_checkpoint.py",
    "test/test_power_wake_readiness.py",
    "test/jetson_power_wake_smoke.py",
    "test/jetson_ros_tcp_resume_smoke.py",
    "test/jetson_ros_partial_resume_smoke.sh",
    "test/test_edge_agent_selfcheck.py",
    "test/jetson_current_validation_summary.json",
)


def main():
    password = sys.stdin.readline().rstrip("\r\n") if not sys.stdin.isatty() else getpass.getpass()
    if not password:
        raise SystemExit("SSH password required on stdin")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password, timeout=10)
    try:
        sftp = client.open_sftp()
        try:
            for name in FILES:
                sftp.put(str(ROOT / name), f"{REMOTE}/{name}")
        finally:
            sftp.close()
        command = (
            "source /opt/ros/humble/setup.bash && "
            f"source {shlex.quote(REMOTE)}/install/setup.bash && "
            f"cd {shlex.quote(REMOTE)} && "
            "bash -n scripts/start_llama_server.sh && "
            "test -f /home/jetson/Desktop/models/Qwen3.5-4B-UD-Q4_K_XL/Qwen3.5-4B-UD-Q4_K_XL.gguf && "
            "med-agent/bin/python -m unittest discover -s test -p test_device_binding.py && "
            "med-agent/bin/python -m unittest discover -s test -p test_cloud_client_failover.py && "
            "med-agent/bin/python -m unittest discover -s test -p test_cloud_transport_checkpoint.py && "
            "med-agent/bin/python -m unittest discover -s test -p test_power_wake_readiness.py && "
            "med-agent/bin/python test/test_edge_agent_selfcheck.py && "
            "timeout 30s med-agent/bin/python test/jetson_power_wake_smoke.py && "
            "timeout 60s med-agent/bin/python test/jetson_device_card_delivery_smoke.py && "
            "timeout 125s bash test/jetson_ros_partial_resume_smoke.sh jetson_ros_tcp_resume_smoke.py"
        )
        _, stdout, stderr = client.exec_command("bash -lc " + shlex.quote(command), timeout=160)
        status = stdout.channel.recv_exit_status()
        output = stdout.read().decode("utf-8", errors="replace")
        errors = stderr.read().decode("utf-8", errors="replace")
        for line in output.splitlines():
            if line.startswith(("RESULT:", "DEVICE_CARD_RESULT=", "TCP_RESUME_RESULT=", "POWER_WAKE_RESULT=")):
                print(line)
        if status:
            print(output[-4000:], file=sys.stderr)
            print(errors[-4000:], file=sys.stderr)
            raise SystemExit(status)
        with client.open_sftp() as sftp:
            sftp.get(f"{REMOTE}/test/jetson_device_card_delivery_result.json",
                     str(ROOT / "test/jetson_device_card_delivery_result.json"))
            sftp.get(f"{REMOTE}/test/jetson_ros_tcp_resume_result.json",
                     str(ROOT / "test/jetson_ros_tcp_resume_result.json"))
            sftp.get(f"{REMOTE}/test/jetson_power_wake_result.json",
                     str(ROOT / "test/jetson_power_wake_result.json"))
    finally:
        client.close()


if __name__ == "__main__":
    main()
