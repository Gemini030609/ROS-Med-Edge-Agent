"""Stage current ROS Python source in Jetson /tmp and smoke-start AgentNode."""

import getpass
import io
from pathlib import Path
import shlex
import sys
import tarfile
import time

import paramiko


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src/med_agent"
FAST_SMOKE = ROOT / "test/jetson_agent_fast_smoke.py"
SLOW_SMOKE = ROOT / "test/jetson_agent_slow_smoke.py"
SLOW_SHELL = ROOT / "test/jetson_slow_smoke.sh"
TTS_STREAM_SMOKE = ROOT / "test/jetson_tts_stream_smoke.py"
REMOTE = "/tmp/med-agent-current-source-eval"
INCLUDE = ("med_agent", "utils", "config", "knowledge_base", "knowledge_graph")


def archive() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for folder in INCLUDE:
            for path in (PACKAGE / folder).rglob("*"):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                if path.suffix not in (".py", ".yaml", ".json", ".md"):
                    continue
                info = tar.gettarinfo(path, arcname=str(path.relative_to(PACKAGE)).replace("\\", "/"))
                info.mtime = 0
                with path.open("rb") as source:
                    tar.addfile(info, source)
        for smoke_file in (FAST_SMOKE, SLOW_SMOKE, SLOW_SHELL, TTS_STREAM_SMOKE):
            info = tar.gettarinfo(smoke_file, arcname=smoke_file.name)
            info.mtime = 0
            with smoke_file.open("rb") as source:
                tar.addfile(info, source)
    return buffer.getvalue()


def main() -> int:
    rag_enabled = "--rag" in sys.argv[1:]
    fast_smoke = "--fast" in sys.argv[1:]
    slow_smoke = "--slow" in sys.argv[1:]
    tts_smoke = "--tts" in sys.argv[1:]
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
        data = archive()
        sftp = client.open_sftp()
        try:
            with sftp.open(f"{REMOTE}/source.tar.gz", "wb") as remote:
                remote.write(data)
        finally:
            sftp.close()
        command = (
            f"cd {REMOTE} && tar -xzf source.tar.gz && "
            "source /opt/ros/humble/setup.bash && "
            "source ~/Desktop/med-agent_ws/install/setup.bash && "
            f"export ROS_HOME={REMOTE}/.ros && "
            "export ROS_DOMAIN_ID=190 && "
            f"export MED_AGENT_KB_DIR={REMOTE}/knowledge_base && "
            "export MED_AGENT_TTS_MODEL_DIR=$HOME/Desktop/med-agent_ws/install/med_agent/share/med_agent/MODELS/tts/zh && "
            "export MED_AGENT_OFFLINE_HOST=http://127.0.0.1:19099 && "
            f"export PYTHONPATH={REMOTE}:$PYTHONPATH && "
            f"export MED_AGENT_CONFIG={REMOTE}/config/med_agent_config.yaml && "
            "export PYTHONUNBUFFERED=1 && "
            "export PYTHONFAULTHANDLER=1 && "
            + ("export MED_AGENT_TTS_NO_PLAYBACK=1 && " if tts_smoke else "")
            + ("bash jetson_slow_smoke.sh" if slow_smoke else
               "timeout 50s ~/Desktop/med-agent_ws/med-agent/bin/python jetson_tts_stream_smoke.py" if tts_smoke else
               "timeout 25s ~/Desktop/med-agent_ws/med-agent/bin/python "
            + ("jetson_agent_fast_smoke.py" if fast_smoke else (
                "-m med_agent.agent_node --ros-args "
                f"-p rag_enabled:={'true' if rag_enabled else 'false'} "
                "-p power_l2_enabled:=false")))
        )
        if tts_smoke:
            # Keep the SSH channel responsive while PortAudio/ROS teardown may block.
            result_path = f"{REMOTE}/tts_result.log"
            wrapped = (
                f"rm -f {shlex.quote(result_path)}; "
                f"(bash -lc {shlex.quote(command)} >{shlex.quote(result_path)} 2>&1; "
                f"printf '\\n__EXIT__=%s\\n' $? >>{shlex.quote(result_path)}) &"
            )
            _, stdout, stderr = client.exec_command(f"bash -lc {shlex.quote(wrapped)}", timeout=10)
            stdout.channel.close()
            stderr.channel.close()
            deadline = time.time() + 75
            content = ""
            while time.time() < deadline:
                try:
                    sftp = client.open_sftp()
                    try:
                        with sftp.open(result_path, "r") as remote_log:
                            content = remote_log.read().decode("utf-8", errors="replace")
                    finally:
                        sftp.close()
                except (IOError, OSError):
                    pass
                if "__EXIT__=" in content:
                    break
                time.sleep(1)
            print(content, end="")
            marker = content.rsplit("__EXIT__=", 1)[-1].strip().splitlines()[0] if "__EXIT__=" in content else "124"
            code = int(marker) if marker.lstrip("-").isdigit() else 124
        else:
            _, stdout, stderr = client.exec_command(f"bash -lc {shlex.quote(command)}", timeout=170)
            print(stdout.read().decode("utf-8", errors="replace"), end="")
            print(stderr.read().decode("utf-8", errors="replace"), file=sys.stderr, end="")
            code = stdout.channel.recv_exit_status()
        print(f"exit={code}; staged_bytes={len(data)}")
        return 0 if code in (0, 124) else code
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
