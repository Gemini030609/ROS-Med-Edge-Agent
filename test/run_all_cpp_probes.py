"""Run every cpp_*_probe.py on the Jetson in an isolated ROS domain.

Each probe is self-contained: it launches the installed C++ node(s), publishes
input, and prints a JSON verdict. This runner transfers the probes, executes
them sequentially with a per-probe timeout, and prints a summary table.

Password is read from stdin (never stored). Usage:

    '111111' | python test/run_all_cpp_probes.py
    '111111' | python test/run_all_cpp_probes.py --only session,lease_timeout
    '111111' | python test/run_all_cpp_probes.py --no-sync
"""

from __future__ import annotations

import argparse
import json
import posixpath
import sys
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parents[1]
HOST = "192.168.0.100"
USER = "jetson"
REMOTE_ROOT = "/home/jetson/Desktop/med-agent_ws"
REMOTE_TEST = REMOTE_ROOT + "/test"


def connect(password: str) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username=USER, password=password, timeout=12,
                   banner_timeout=12, auth_timeout=12)
    return client


def mkdirs(sftp: paramiko.SFTPClient, path: str) -> None:
    current = ""
    for piece in path.strip("/").split("/"):
        current += "/" + piece
        try:
            sftp.stat(current)
        except FileNotFoundError:
            sftp.mkdir(current)


def local_probes() -> list[Path]:
    return sorted((ROOT / "test").glob("cpp_*probe.py"))


def sync(sftp: paramiko.SFTPClient, probes: list[Path]) -> None:
    mkdirs(sftp, REMOTE_TEST)
    for probe in probes:
        sftp.put(str(probe), posixpath.join(REMOTE_TEST, probe.name))


def run_remote(client: paramiko.SSHClient, probe_name: str, timeout: int) -> dict:
    # Kill any leftover agent/node processes from a prior probe so it does not
    # leak a stale publisher into this probe's ROS domain (flaky discovery).
    # Run cleanup in its own SSH exec: the probe command line below contains the
    # ".../agent_cpp_node" path, so a combined pkill -f would match and kill the
    # very shell running the probe.
    cleanup = (
        "pkill -f '[a]gent_cpp_node' 2>/dev/null; pkill -f '[a]sr_cpp_node' 2>/dev/null; "
        "pkill -f '[h]ealth_runtime_cpp_node' 2>/dev/null; pkill -f '[t]ts_cpp_node' 2>/dev/null; "
        "pkill -f '[h]ealth_analysis_cpp_node' 2>/dev/null; "
        "pkill -f '[p]atent_runtime' 2>/dev/null; "
        "rm -rf /tmp/patent-* /tmp/diag-home /tmp/cpp-agent-graph-hitl-home /tmp/med-agent-synth-voice 2>/dev/null; "
        # Wait until any previously launched node process has actually exited so
        # its DDS participant does not linger into the next probe's domain.
        "for i in $(seq 1 40); do "
        "pgrep -f '[a]gent_cpp_node|[a]sr_cpp_node|[h]ealth_runtime_cpp_node|[t]ts_cpp_node|[h]ealth_analysis_cpp_node' >/dev/null 2>&1 || break; "
        "sleep 0.25; done; sleep 0.3; "
    )
    _, cleanup_out, _ = client.exec_command(cleanup, timeout=15)
    cleanup_out.channel.recv_exit_status()
    extra = ""
    if probe_name == "cpp_agent_graph_hitl_probe.py":
        extra = f" {REMOTE_ROOT}/install/med_agent_cpp/lib/med_agent_cpp/agent_cpp_node"
    elif probe_name == "cpp_health_analysis_probe.py":
        extra = f" {REMOTE_ROOT}/install/med_agent_cpp/lib/med_agent_cpp/health_analysis_cpp_node"
    # Source the workspace overlay so both PYTHONPATH and LD_LIBRARY_PATH point
    # at the built interfaces typesupport libraries (needed by probes that import
    # generated srv types such as HealthParse). Fall back to explicit PYTHONPATH.
    workspace_setup = (
        f"if [ -f {REMOTE_ROOT}/install/setup.bash ]; then source {REMOTE_ROOT}/install/setup.bash; fi; "
        f"if [ -f {REMOTE_ROOT}/.env ]; then set -a; . {REMOTE_ROOT}/.env; set +a; fi; "
        f"export PYTHONPATH={REMOTE_ROOT}/install/interfaces/local/lib/python3.10/dist-packages:"
        f"{REMOTE_ROOT}/install/med_agent/local/lib/python3.10/dist-packages:$PYTHONPATH; "
    )
    command = (
        "source /opt/ros/humble/setup.bash && "
        f"cd {REMOTE_ROOT} && "
        f"{workspace_setup} "
        # RTPS derives UDP ports from the domain id and fails above 232.
        f"ROS_DOMAIN_ID=$((RANDOM%70+150)) MED_AGENT_WS={REMOTE_ROOT} "
        f"timeout {timeout} python3 test/{probe_name}{extra} < /dev/null"
    )
    _, stdout, stderr = client.exec_command("bash -lc " + _q(command), timeout=timeout + 30)
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    verdict = None
    for line in reversed(out.strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                verdict = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    return {"probe": probe_name, "rc": code, "verdict": verdict,
            "stdout_tail": out[-500:], "stderr_tail": err[-300:]}


def _q(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    parser.add_argument("--no-sync", action="store_true")
    parser.add_argument("--timeout", type=int, default=45)
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()

    password = (sys.stdin.readline().rstrip("\r\n")
                if not sys.stdin.isatty() else __import__("getpass").getpass("Jetson password: "))
    if not password:
        print("missing password", file=sys.stderr)
        return 2

    probes = local_probes()
    if args.only:
        keep = {x.strip() for x in args.only.split(",") if x.strip()}
        probes = [p for p in probes if any(k in p.stem for k in keep)]

    client = connect(password)
    results = []
    try:
        if not args.no_sync:
            sftp = client.open_sftp()
            try:
                sync(sftp, probes)
            finally:
                sftp.close()
        for probe in probes:
            print(f"[probe] {probe.name}", flush=True)
            probe_timeout = 130 if probe.name == "cpp_agent_graph_hitl_probe.py" else args.timeout
            try:
                res = run_remote(client, probe.name, probe_timeout)
            except Exception as exc:  # noqa: BLE001 - report and continue
                res = {"probe": probe.name, "rc": -1, "verdict": None, "error": str(exc)}
            results.append(res)
            status = _status(res)
            print(f"    -> {status}", flush=True)
    finally:
        client.close()

    passed = sum(1 for r in results if _status(r) == "PASS")
    failed = [r for r in results if _status(r) != "PASS"]
    print("\n=== SUMMARY ===")
    print(f"total={len(results)} passed={passed} failed={len(failed)}")
    for r in failed:
        print(f"FAIL {r['probe']} rc={r.get('rc')} verdict={json.dumps(r.get('verdict'), ensure_ascii=False)}")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if not failed else 1


def _status(res: dict) -> str:
    if res.get("error"):
        return "ERROR"
    verdict = res.get("verdict") or {}
    if res.get("rc") == 0 and verdict.get("status") == "passed":
        return "PASS"
    if res.get("rc") == 0 and not verdict:
        return "PASS"  # probe exited 0 without JSON verdict
    return "FAIL"


if __name__ == "__main__":
    raise SystemExit(main())
