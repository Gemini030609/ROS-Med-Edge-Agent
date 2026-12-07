"""Stage and run the isolated ROS health timeline context test on Jetson."""

from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import shlex

import paramiko

from jetson_health_runtime_smoke import make_archive


ROOT = Path(__file__).resolve().parents[1]
REMOTE = "/tmp/med-agent-health-timeline-context-eval"
WORKSPACE = "/home/jetson/Desktop/med-agent_ws"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", action="store_true",
                        help="run from the deployed Jetson workspace")
    parser.add_argument("--qwen", action="store_true",
                        help="run a real Qwen turn from the deployed workspace")
    args = parser.parse_args()
    password = os.environ.get("MED_AGENT_JETSON_PASSWORD") or getpass.getpass("Jetson password: ")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password, timeout=10)
    try:
        if args.qwen:
            command = (
                "set -e; source /opt/ros/humble/setup.bash; "
                "source ~/Desktop/med-agent_ws/install/setup.bash; "
                f"export ROS_DOMAIN_ID=193 PYTHONPATH={WORKSPACE}/src/med_agent:$PYTHONPATH; "
                f"cd {shlex.quote(WORKSPACE)}; "
                "~/Desktop/med-agent_ws/med-agent/bin/python "
                "test/jetson_health_timeline_qwen_turn.py"
            )
        elif args.workspace:
            command = (
                "set -e; source /opt/ros/humble/setup.bash; "
                "source ~/Desktop/med-agent_ws/install/setup.bash; "
                f"export ROS_DOMAIN_ID=191 ROS_HOME={REMOTE}/.ros "
                f"PYTHONPATH={WORKSPACE}/src/med_agent:$PYTHONPATH; "
                f"cd {shlex.quote(WORKSPACE)}; "
                "~/Desktop/med-agent_ws/med-agent/bin/python -m unittest discover "
                "-s test -p test_health_timeline_context.py -v; "
                "~/Desktop/med-agent_ws/med-agent/bin/python "
                "test/jetson_health_timeline_context_device.py"
            )
        else:
            sftp = client.open_sftp()
            with sftp.open(f"{REMOTE}.tar.gz", "wb") as target:
                target.write(make_archive())
            sftp.put(str(Path(__file__).with_name("jetson_health_timeline_context_device.py")),
                     f"{REMOTE}-device.py")
            sftp.close()
            command = (
                f"mkdir -p {shlex.quote(REMOTE)}; "
                f"tar -xzf {shlex.quote(REMOTE)}.tar.gz -C {shlex.quote(REMOTE)}; "
                f"cp {shlex.quote(REMOTE)}-device.py {shlex.quote(REMOTE)}/timeline_device.py; "
                "source /opt/ros/humble/setup.bash; "
                "source ~/Desktop/med-agent_ws/install/setup.bash; "
                f"export ROS_DOMAIN_ID=191 ROS_HOME={REMOTE}/.ros PYTHONPATH={REMOTE}:$PYTHONPATH; "
                f"cd {shlex.quote(REMOTE)}; "
                "~/Desktop/med-agent_ws/med-agent/bin/python timeline_device.py"
            )
        _, stdout, stderr = client.exec_command(
            f"bash -lc {shlex.quote(command)}", timeout=90)
        output = stdout.read().decode("utf-8", errors="replace")
        errors = stderr.read().decode("utf-8", errors="replace")
        marker_name = "QWEN_TIMELINE_RESULT=" if args.qwen else "TIMELINE_CONTEXT_RESULT="
        marker = next((line.split("=", 1)[1] for line in output.splitlines()
                       if line.startswith(marker_name)), None)
        if marker:
            result = json.loads(marker)
            result["source"] = "deployed_workspace" if (args.workspace or args.qwen) else "isolated_staging"
            result_name = ("jetson_health_timeline_qwen_result.json" if args.qwen
                           else "jetson_health_timeline_context_result.json")
            (ROOT / "test" / result_name).write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(output[-4000:])
        if errors:
            print(errors[-4000:])
        return stdout.channel.recv_exit_status()
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
