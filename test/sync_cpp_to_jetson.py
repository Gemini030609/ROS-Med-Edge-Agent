"""Synchronize the C++ ROS workspace and run a remote build.

The password is read from stdin and is never stored in the workspace or output.
Only source/build files and the C++ probes are transferred; generated build and
historical result directories are left untouched.
"""

from __future__ import annotations

import getpass
import posixpath
import shlex
import sys
from pathlib import Path

import paramiko


ROOT = Path(__file__).resolve().parents[1]
REMOTE_ROOT = "/home/jetson/Desktop/med-agent_ws"


def manifest() -> list[str]:
    paths: set[str] = set()
    roots = (
        ROOT / "src" / "med_agent_cpp",
    )
    for base in roots:
        for path in base.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                paths.add(path.relative_to(ROOT).as_posix())
    for relative in (
        "src/med_agent/launch/med_agent.launch.py",
        "src/med_agent/package.xml",
        "src/med_agent/config/med_agent_config.yaml",
        "test/cpp_agent_graph_hitl_probe.py",
        "test/cpp_health_analysis_probe.py",
        "test/cpp_health_runtime_probe.py",
        "test/cpp_deep_idle_monitor_probe.py",
        "test/cpp_cloud_live_probe.py",
        "test/cpp_duplicate_medication_probe.py",
        "src/med_agent/config/medication_safety_rules.json",
        "test/tts_cpp_topic_smoke.sh",
        "rag_manager_cpp_test.sh",
    ):
        if (ROOT / relative).is_file():
            paths.add(relative)
    return sorted(paths)


def mkdirs(sftp: paramiko.SFTPClient, path: str) -> None:
    pieces = path.strip("/").split("/")
    current = ""
    for piece in pieces:
        current += "/" + piece
        try:
            sftp.stat(current)
        except FileNotFoundError:
            sftp.mkdir(current)


def main() -> int:
    password = (getpass.getpass("Jetson password: ") if sys.stdin.isatty()
                else sys.stdin.readline().rstrip("\r\n"))
    if not password:
        print("missing password", file=sys.stderr)
        return 2
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password,
                   timeout=12, banner_timeout=12, auth_timeout=12)
    try:
        sftp = client.open_sftp()
        try:
            files = manifest()
            for relative in files:
                destination = posixpath.join(REMOTE_ROOT, relative)
                mkdirs(sftp, posixpath.dirname(destination))
                sftp.put(str(ROOT / relative), destination)
        finally:
            sftp.close()

        command = (
            "source /opt/ros/humble/setup.bash && "
            f"cd {shlex.quote(REMOTE_ROOT)} && "
            "colcon build --packages-select med_agent_cpp "
            "--cmake-args -DBUILD_DASHBOARD=OFF -DBUILD_NV_CAMERA=OFF"
        )
        _, stdout, stderr = client.exec_command(
            "bash -lc " + shlex.quote(command), timeout=900)
        output = stdout.read().decode("utf-8", errors="replace")
        error = stderr.read().decode("utf-8", errors="replace")
        code = stdout.channel.recv_exit_status()
        print(output, end="")
        print(error, file=sys.stderr, end="")
        print(f"SYNC_FILES={len(files)}")
        print(f"BUILD_RC={code}")
        return code
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
