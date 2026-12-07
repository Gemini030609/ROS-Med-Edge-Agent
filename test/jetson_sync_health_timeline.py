"""Inspect or deploy the tested health timeline changes to the Jetson workspace."""

from __future__ import annotations

import argparse
import difflib
import getpass
import hashlib
import os
from pathlib import Path
import shlex
import uuid

import paramiko


ROOT = Path(__file__).resolve().parents[1]
REMOTE_ROOT = "/home/jetson/Desktop/med-agent_ws"
FILES = (
    "src/med_agent/utils/health_event_timeline.py",
    "src/med_agent/utils/cerebellum.py",
    "src/med_agent/med_agent/health_runtime_node.py",
    "src/med_agent/med_agent/agent_node.py",
    "test/test_health_timeline_context.py",
    "test/jetson_health_timeline_context_device.py",
    "test/jetson_health_timeline_qwen_turn.py",
    "test/jetson_health_timeline_context_result.json",
    "test/jetson_health_timeline_qwen_result.json",
    "test/jetson_current_validation_summary.json",
)


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()[:12]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--verify-installed", action="store_true")
    args = parser.parse_args()
    password = os.environ.get("MED_AGENT_JETSON_PASSWORD") or getpass.getpass("Jetson password: ")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password, timeout=10)
    try:
        sftp = client.open_sftp()
        changed = []
        for relative in FILES:
            local = (ROOT / relative).read_bytes()
            remote_path = f"{REMOTE_ROOT}/{relative}"
            try:
                with sftp.open(remote_path, "rb") as stream:
                    remote = stream.read()
            except FileNotFoundError:
                remote = None
            if remote == local:
                print(f"SAME {relative} {digest(local)}")
                continue
            print(f"DIFF {relative} local={digest(local)} remote={digest(remote) if remote is not None else 'missing'}")
            if remote is not None:
                diff = list(difflib.unified_diff(
                    remote.decode("utf-8").splitlines(),
                    local.decode("utf-8").splitlines(),
                    fromfile="Jetson", tofile="local", lineterm=""))
                for line in diff[:90]:
                    print(line)
                if len(diff) > 90:
                    print(f"... {len(diff) - 90} further diff lines")
            changed.append((relative, remote_path, remote))
        if args.apply:
            backup_root = f"/tmp/med-agent-health-timeline-backup-{uuid.uuid4().hex[:12]}"
            try:
                sftp.mkdir(backup_root)
            except OSError:
                pass
            for relative, remote_path, old in changed:
                if old is not None:
                    backup = f"{backup_root}/{relative.replace('/', '__')}"
                    with sftp.open(backup, "wb") as stream:
                        stream.write(old)
                sftp.put(str(ROOT / relative), remote_path)
                with sftp.open(remote_path, "rb") as stream:
                    if stream.read() != (ROOT / relative).read_bytes():
                        raise IOError(f"deployment verification failed: {relative}")
                print(f"DEPLOYED {relative}")
            print(f"Backup: {backup_root}")
        else:
            print(f"Changed files: {len(changed)}; inspection only")
        if args.verify_installed:
            code = (
                "import json; "
                "from med_agent.agent_node import AgentNode; "
                "from med_agent.health_runtime_node import HealthRuntimeNode; "
                "from utils.health_event_timeline import ModalityEvent; "
                "checks = {'timeline_subscriber': hasattr(AgentNode, '_on_health_timeline'), "
                "'auto_asr': hasattr(HealthRuntimeNode, '_on_asr_event'), "
                "'auto_vision': hasattr(HealthRuntimeNode, '_on_vision_event'), "
                "'millisecond_unit': ModalityEvent('vital', 1700000000000, 'd').corrected_ts == 1700000000000}; "
                "print(json.dumps(checks)); assert all(checks.values())"
            )
            command = (
                "source /opt/ros/humble/setup.bash; "
                "source ~/Desktop/med-agent_ws/install/setup.bash; "
                f"cd {shlex.quote(REMOTE_ROOT)}; "
                f"~/Desktop/med-agent_ws/med-agent/bin/python -c {shlex.quote(code)}"
            )
            _, stdout, stderr = client.exec_command(
                f"bash -lc {shlex.quote(command)}", timeout=30)
            print("Installed import checks: " + stdout.read().decode("utf-8", errors="replace").strip())
            errors = stderr.read().decode("utf-8", errors="replace").strip()
            if errors:
                print(errors[-2000:])
            if stdout.channel.recv_exit_status() != 0:
                return 1
        sftp.close()
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
