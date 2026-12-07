"""Build the changed C++ ASR policy and run the virtual microphone probe on Jetson.

Read the SSH password from stdin; never store it in this script or results.
"""

import getpass
from pathlib import Path
import shlex
import sys

import paramiko


ROOT = Path(__file__).resolve().parents[1]
REMOTE = "/home/jetson/Desktop/med-agent_ws"
FILES = (
    "src/med_agent_cpp/include/med_agent_cpp/asr/barge_in_policy.h",
    "test/jetson_no_wake_barge_in_probe.py",
)


def main():
    password = (getpass.getpass("Jetson password: ") if sys.stdin.isatty()
                else sys.stdin.readline().rstrip("\r\n"))
    if not password:
        return 2
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password, timeout=10)
    try:
        sftp = client.open_sftp()
        try:
            for relative in FILES:
                sftp.put(str(ROOT / relative), f"{REMOTE}/{relative}")
        finally:
            sftp.close()
        command = (
            "source /opt/ros/humble/setup.bash && "
            f"cd {shlex.quote(REMOTE)} && "
            "colcon build --packages-select med_agent_cpp --symlink-install "
            "> /tmp/med-agent-no-wake-build.log 2>&1 && "
            "source install/setup.bash && "
            "med-agent/bin/python test/jetson_no_wake_barge_in_probe.py"
        )
        _, stdout, stderr = client.exec_command(
            f"bash -lc {shlex.quote(command)}", timeout=240)
        result = stdout.read().decode("utf-8", errors="replace")
        error = stderr.read().decode("utf-8", errors="replace")
        code = stdout.channel.recv_exit_status()
        print(result, end="")
        print(error, file=sys.stderr, end="")
        if code:
            _, log, _ = client.exec_command(
                "tail -n 70 /tmp/med-agent-no-wake-build.log", timeout=10)
            print(log.read().decode("utf-8", errors="replace"), file=sys.stderr)
        else:
            sftp = client.open_sftp()
            try:
                sftp.get(f"{REMOTE}/test/jetson_no_wake_barge_in_result.json",
                         str(ROOT / "test/jetson_no_wake_barge_in_result.json"))
            finally:
                sftp.close()
        return code
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
