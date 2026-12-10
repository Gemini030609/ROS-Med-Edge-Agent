"""Run the deployed C++ ROS smoke probes on the Jetson and save no secrets."""

from __future__ import annotations

import getpass
import json
import shlex
import sys

import paramiko


REMOTE = "/home/jetson/Desktop/med-agent_ws"


def main() -> int:
    password = (getpass.getpass("Jetson password: ") if sys.stdin.isatty()
                else sys.stdin.readline().rstrip("\r\n"))
    if not password:
        return 2
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password,
                   timeout=12, banner_timeout=12, auth_timeout=12)
    commands = [
        ("health_runtime", "export ROS_DOMAIN_ID=91; "
         "med-agent/bin/python test/cpp_health_runtime_probe.py"),
        ("health_analysis", "export ROS_DOMAIN_ID=91; "
         "med-agent/bin/python test/cpp_health_analysis_probe.py "
         "install/med_agent_cpp/lib/med_agent_cpp/health_analysis_cpp_node"),
        ("agent_graph_hitl", "export ROS_DOMAIN_ID=91; "
         "med-agent/bin/python test/cpp_agent_graph_hitl_probe.py "
         "install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"),
        ("tts_stream", "bash test/tts_cpp_topic_smoke.sh"),
        ("rag_switch", "bash rag_manager_cpp_test.sh"),
    ]
    results = []
    try:
        for name, body in commands:
            command = ("source /opt/ros/humble/setup.bash && "
                       f"source {shlex.quote(REMOTE)}/install/setup.bash && "
                       f"cd {shlex.quote(REMOTE)} && {body}")
            _, stdout, stderr = client.exec_command(
                "bash -lc " + shlex.quote(command), timeout=180)
            out = stdout.read().decode("utf-8", errors="replace")
            err = stderr.read().decode("utf-8", errors="replace")
            code = stdout.channel.recv_exit_status()
            results.append({"name": name, "returncode": code,
                            "stdout": out, "stderr": err})
            print(f"[{name}] rc={code}")
            if out:
                print(out, end="")
            if err:
                print(err, file=sys.stderr, end="")
    finally:
        client.close()
    print(json.dumps({"status": "passed" if all(r["returncode"] == 0 for r in results)
                      else "failed", "results": results},
                     ensure_ascii=False, indent=2))
    return 0 if all(r["returncode"] == 0 for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
