"""Check Web UI session and source-address gates on the installed Jetson stack."""

import json
import os
from pathlib import Path
import tempfile

import rclpy

import med_agent.web_ui_node as web


def main():
    with tempfile.TemporaryDirectory(prefix="med-agent-web-access-") as temp:
        os.environ["ROS_HOME"] = temp
        rclpy.init(args=["--ros-args", "-p", "camera_enabled:=false"])
        node = web.WebUINode()
        web.web_ui_node = node
        node.password = "test-only-password"
        node.ip_whitelist = ["127.0.0.1/32"]
        denied = None
        allowed = None
        try:
            client = web.app.test_client()
            with web.app.test_request_context(
                "/api/device/list",
                headers={"X-Forwarded-For": "127.0.0.1"},
                environ_base={"REMOTE_ADDR": "192.0.2.1"},
            ):
                actual_ip = web.get_client_ip()
                spoofed_ip_blocked = not web._socket_access_ok()

            # Flask-SocketIO's in-process client has no network peer address.
            # The spoof test above covers the address gate with an explicit peer.
            node.ip_whitelist = []
            denied = web.socketio.test_client(web.app, flask_test_client=client)
            unauthenticated_rejected = not denied.is_connected()

            with client.session_transaction() as session:
                session["authenticated"] = False
            false_session_http_rejected = client.get("/api/device/list").status_code == 401
            false_session_socket = web.socketio.test_client(
                web.app, flask_test_client=client)
            false_session_socket_rejected = not false_session_socket.is_connected()

            with client.session_transaction() as session:
                session["authenticated"] = True
            logged_in_http = client.get("/api/device/list").status_code == 200
            node.ip_whitelist = ["127.0.0.1/32"]
            spoofed_http_rejected = client.get(
                "/api/device/list",
                headers={"X-Forwarded-For": "127.0.0.1"},
                environ_overrides={"REMOTE_ADDR": "192.0.2.1"},
            ).status_code == 403
            node.ip_whitelist = []
            allowed = web.socketio.test_client(web.app, flask_test_client=client)
            authenticated_connected = allowed.is_connected()
            result = {
                "device": "192.168.0.100",
                "test": "Web UI authenticated Socket.IO and untrusted forwarded IP",
                "remote_ip": actual_ip,
                "forwarded_header_spoof_blocked": spoofed_ip_blocked,
                "forwarded_header_http_rejected": spoofed_http_rejected,
                "unauthenticated_socket_rejected": unauthenticated_rejected,
                "false_session_http_rejected": false_session_http_rejected,
                "false_session_socket_rejected": false_session_socket_rejected,
                "authenticated_http_allowed": logged_in_http,
                "authenticated_socket_connected": authenticated_connected,
                "fixed_legacy_secret_removed": web.app.config["SECRET_KEY"] != "med-agent-web-ui-secret-key",
            }
            result["passed"] = all((
                result["forwarded_header_spoof_blocked"],
                result["forwarded_header_http_rejected"],
                result["unauthenticated_socket_rejected"],
                result["false_session_http_rejected"],
                result["false_session_socket_rejected"],
                result["authenticated_http_allowed"],
                result["authenticated_socket_connected"],
                result["fixed_legacy_secret_removed"],
            ))
            Path(__file__).with_name("jetson_web_access_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(json.dumps(result, ensure_ascii=True))
            if not result["passed"]:
                raise SystemExit(1)
        finally:
            if allowed and allowed.is_connected():
                allowed.disconnect()
            if denied and denied.is_connected():
                denied.disconnect()
            web.web_ui_node = None
            node.destroy_node()
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
