"""Upload TTS smoke script to Jetson /tmp and run with its existing model."""

import getpass
from pathlib import Path
import shlex
import sys

import paramiko


REMOTE = "/tmp/med-agent-tts-smoke"
SCRIPT = Path(__file__).with_name("jetson_tts_smoke.py")


def main() -> int:
    password = sys.stdin.readline().rstrip("\r\n") if not sys.stdin.isatty() else getpass.getpass()
    if not password:
        return 2
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password, timeout=10)
    try:
        _, stdout, stderr = client.exec_command(f"mkdir -p {shlex.quote(REMOTE)}", timeout=10)
        if stdout.channel.recv_exit_status() != 0:
            print(stderr.read().decode(), file=sys.stderr)
            return 1
        sftp = client.open_sftp()
        try:
            sftp.put(str(SCRIPT), f"{REMOTE}/{SCRIPT.name}")
        finally:
            sftp.close()
        command = (
            "source /opt/ros/humble/setup.bash && "
            "source ~/Desktop/med-agent_ws/install/setup.bash && "
            f"cd {REMOTE} && "
            "~/Desktop/med-agent_ws/med-agent/bin/python jetson_tts_smoke.py"
        )
        _, stdout, stderr = client.exec_command(f"bash -lc {shlex.quote(command)}", timeout=90)
        print(stdout.read().decode("utf-8", errors="replace"), end="")
        print(stderr.read().decode("utf-8", errors="replace"), file=sys.stderr, end="")
        return stdout.channel.recv_exit_status()
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
