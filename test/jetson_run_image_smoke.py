"""Upload the current image node to /tmp and run its hardware smoke test."""

import getpass
from pathlib import Path
import shlex
import sys

import paramiko


ROOT = Path(__file__).resolve().parents[1]
REMOTE = "/tmp/med-agent-image-smoke"
FILES = {
    ROOT / "src/med_agent/med_agent/image_capture_node.py": "image_capture_node.py",
    ROOT / "test/jetson_image_smoke.py": "jetson_image_smoke.py",
}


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
            for source, name in FILES.items():
                sftp.put(str(source), f"{REMOTE}/{name}")
        finally:
            sftp.close()
        command = (
            "source /opt/ros/humble/setup.bash && "
            "source ~/Desktop/med-agent_ws/install/setup.bash && "
            f"cd {REMOTE} && python3 jetson_image_smoke.py"
        )
        _, stdout, stderr = client.exec_command(f"bash -lc {shlex.quote(command)}", timeout=70)
        print(stdout.read().decode("utf-8", errors="replace"), end="")
        print(stderr.read().decode("utf-8", errors="replace"), file=sys.stderr, end="")
        return stdout.channel.recv_exit_status()
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
