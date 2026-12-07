"""Read-only Jetson deployment probe; password is read from stdin."""

import getpass
import shlex
import sys

import paramiko


COMMANDS = {
    "identity": "hostname; uname -m; date -u +%FT%TZ",
    "ros_package": (
        "source /opt/ros/humble/setup.bash && "
        "source ~/Desktop/med-agent_ws/install/setup.bash && "
        "ros2 pkg prefix med_agent && "
        "ros2 launch med_agent med_agent.launch.py --show-args"
    ),
    "deployment": (
        "for p in utils/cerebellum.py utils/cascade_router.py "
        "utils/medication_safety_guard.py knowledge_base/medical_graph.json; do "
        "if test -f \"$HOME/Desktop/med-agent_ws/src/med_agent/$p\"; "
        "then printf 'present %s\\n' \"$p\"; "
        "else printf 'missing %s\\n' \"$p\"; fi; done; "
        "for p in \"$HOME/.ros/med_agent_runtime/rag_active/documents/medical_graph.json\" "
        "\"$HOME/Desktop/med-agent_ws/.ros/med_agent_runtime/rag_active/documents/medical_graph.json\"; do "
        "if test -f \"$p\"; then printf 'active_graph %s\\n' \"$p\"; fi; done"
    ),
    "hardware": "ls /dev/video* 2>/dev/null; pactl list short sources 2>/dev/null",
    "llama": (
        "command -v llama-server || true; "
        "find $HOME/Desktop /tmp -type f -name llama-server -print 2>/dev/null | head -10; "
        "find $HOME/Desktop/models -maxdepth 2 -type f -name '*.gguf' -print 2>/dev/null | head -10; "
        "curl -s -m 2 http://127.0.0.1:9099/health || true; "
        "if curl -fsS -m 2 http://127.0.0.1:19099/health >/dev/null 2>&1; "
        "then printf 'isolated_llama_server_running\\n'; "
        "else printf 'isolated_llama_server_stopped\\n'; fi"
    ),
    "staged_logs": (
        "for p in /tmp/med-agent-current-source-eval/tts_result.log; do "
        "if test -f \"$p\"; then echo ---$p; tail -200 \"$p\"; fi; done; "
        "pgrep -af 'tts_stream_smoke|llama-server' || true"
    ),
    "cleanup_staged": (
        "pkill -TERM -f 'jetson_tts_stream_smoke.py' 2>/dev/null || true; "
        "sleep 1; pkill -KILL -f 'jetson_tts_stream_smoke.py' 2>/dev/null || true; "
        "pgrep -af 'tts_stream_smoke|llama-server' || true"
    ),
}


def main() -> int:
    password = sys.stdin.readline().rstrip("\r\n") if not sys.stdin.isatty() else getpass.getpass()
    if not password:
        print("SSH password required on stdin", file=sys.stderr)
        return 2
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("192.168.0.100", username="jetson", password=password, timeout=10)
    try:
        for label, command in COMMANDS.items():
            print(f"[{label}]")
            _, stdout, stderr = client.exec_command(f"bash -lc {shlex.quote(command)}", timeout=30)
            print(stdout.read().decode("utf-8", errors="replace"), end="")
            error = stderr.read().decode("utf-8", errors="replace")
            if error:
                print(error, file=sys.stderr, end="")
            print(f"exit={stdout.channel.recv_exit_status()}")
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
