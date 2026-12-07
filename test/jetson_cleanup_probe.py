import getpass
import shlex
import sys
import paramiko

password = sys.stdin.readline().strip() if not sys.stdin.isatty() else getpass.getpass()
client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect('192.168.0.100', username='jetson', password=password, timeout=10)
try:
    command = "pids=$(ps -eo pid=,args= | awk '/[j]etson_tts_stream_smoke.py/ {print $1}'); test -z \"$pids\" || kill -TERM $pids 2>/dev/null || true; sleep 1; pids=$(ps -eo pid=,args= | awk '/[j]etson_tts_stream_smoke.py/ {print $1}'); test -z \"$pids\" || kill -KILL $pids 2>/dev/null || true; pgrep -af 'tts_stream_smoke|llama-server' || true"
    _, out, err = client.exec_command(f'bash -lc {shlex.quote(command)}', timeout=15)
    print(out.read().decode(errors='replace'))
    print(err.read().decode(errors='replace'), file=sys.stderr)
finally:
    client.close()
