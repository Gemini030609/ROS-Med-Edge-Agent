"""DeepSeek-only SSH reverse proxy for Jetson tests or a running Agent."""

import argparse
import getpass
import select
import socket
import sys
import threading
import time

import paramiko


HOST = "192.168.0.100"
REMOTE_PORT = 19098
TARGET = "api.deepseek.com:443"


def handle_connect(channel, _origin, _server):
    def serve():
        upstream = None
        try:
            request = b""
            while b"\r\n\r\n" not in request and len(request) < 8192:
                part = channel.recv(4096)
                if not part:
                    return
                request += part
            first = request.split(b"\r\n", 1)[0]
            fields = first.split(b" ")
            if (len(fields) != 3 or fields[0] != b"CONNECT"
                    or fields[1] != TARGET.encode()
                    or fields[2] not in (b"HTTP/1.0", b"HTTP/1.1")):
                channel.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                return
            upstream = socket.create_connection(("api.deepseek.com", 443), timeout=10)
            channel.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            tail = request.split(b"\r\n\r\n", 1)[1]
            if tail:
                upstream.sendall(tail)
            while True:
                ready, _, _ = select.select([channel, upstream], [], [], 45)
                if not ready:
                    break
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    (upstream if source is channel else channel).sendall(data)
        except (OSError, EOFError):
            pass
        finally:
            if upstream is not None:
                upstream.close()
            channel.close()

    threading.Thread(target=serve, daemon=True).start()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="make one small authenticated SDK request")
    parser.add_argument("--ros-live", action="store_true", help="make one isolated ROS AgentNode cloud turn")
    parser.add_argument("--ros-live-unforced", action="store_true", help="run one ROS cloud turn using measured network quality")
    parser.add_argument("--cascade-live", action="store_true", help="run one local Qwen to DeepSeek ROS cascade")
    parser.add_argument("--network-route", action="store_true", help="measure real Agent routing through the relay without an API key")
    parser.add_argument("--serve", action="store_true", help="keep the DeepSeek-only relay available for the running Agent")
    args = parser.parse_args()
    if args.serve and (args.live or args.ros_live or args.ros_live_unforced
                       or args.cascade_live or args.network_route):
        raise SystemExit("--serve cannot be combined with one-shot probes")
    read_secret = getpass.getpass if sys.stdin.isatty() else lambda _: sys.stdin.readline().rstrip("\r\n")
    password = read_secret("Jetson password: ")
    api_key = read_secret("DeepSeek API key: ") if args.live or args.ros_live or args.ros_live_unforced or args.cascade_live else ""
    if not password or ((args.live or args.ros_live or args.ros_live_unforced or args.cascade_live) and not api_key):
        raise SystemExit("missing input")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username="jetson", password=password, timeout=10,
                   look_for_keys=False, allow_agent=False)
    transport = client.get_transport()
    transport.set_keepalive(15)
    transport.request_port_forward("127.0.0.1", REMOTE_PORT, handler=handle_connect)
    try:
        command = (
            "curl -sS --max-time 12 -o /dev/null -w '%{http_code}' "
            "-x http://127.0.0.1:19098 https://api.deepseek.com/v1/models"
        )
        _, stdout, stderr = client.exec_command(command, timeout=16)
        code = stdout.read().decode().strip()
        error = stderr.read().decode().strip()
        print(f"proxy_tls_probe_http_status={code}; exit={stdout.channel.recv_exit_status()}")
        if error:
            print(error)
        if code != "401":
            raise SystemExit(1)

        if args.serve:
            print("relay_ready: Jetson 127.0.0.1:19098 -> api.deepseek.com:443", flush=True)
            while transport.is_active():
                time.sleep(1)
            raise SystemExit("relay SSH connection closed")

        if args.live or args.ros_live or args.ros_live_unforced or args.cascade_live or args.network_route:
            program = "jetson_ros_cloud_smoke.py" if args.ros_live else "jetson_cloud_live_probe.py"
            if args.cascade_live:
                program = "jetson_cascade_qwen_smoke.sh --live-cloud"
            elif args.ros_live_unforced:
                program = "jetson_ros_cloud_smoke.py --real-network"
            elif args.network_route:
                program = "jetson_network_relay_smoke.py"
            command = (
                "cd /home/jetson/Desktop/med-agent_ws; "
                + (". /opt/ros/humble/setup.sh; . install/setup.sh; "
                   + ("export ROS_DOMAIN_ID=190; " if args.ros_live or args.ros_live_unforced else "")
                   if args.ros_live or args.ros_live_unforced or args.network_route else "")
                +
                "HTTPS_PROXY=http://127.0.0.1:19098 "
                "HTTP_PROXY=http://127.0.0.1:19098 "
                "NO_PROXY=127.0.0.1,localhost "
                + (f"bash test/{program}" if args.cascade_live else f"med-agent/bin/python test/{program}")
            )
            stdin, stdout, stderr = client.exec_command(command, timeout=200 if args.cascade_live else 90)
            if not args.network_route:
                stdin.write(api_key + "\n")
                stdin.flush()
            stdin.channel.shutdown_write()
            print(stdout.read().decode(), end="")
            error = stderr.read().decode().strip()
            if error:
                print(error)
            raise SystemExit(stdout.channel.recv_exit_status())
    finally:
        transport.cancel_port_forward("127.0.0.1", REMOTE_PORT)
        client.close()


if __name__ == "__main__":
    main()
