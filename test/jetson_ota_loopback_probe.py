"""Exercise two OTA versions through the real ROS KB switch service."""

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import threading
import time


def archive_bytes(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, payload in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def metadata(version):
    return (f"version: {version}\nembedding_model: probe\n"
            "embedding_dimension: 384\n").encode()


def wait_for(predicate, timeout=35):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def main():
    with tempfile.TemporaryDirectory(prefix="med_agent_ota_probe_") as temp:
        root = Path(temp)
        runtime = root / "med_agent_runtime"
        active = runtime / "rag_active"
        staging = runtime / "rag_staging"
        backup = runtime / "rag_backups"
        state_path = runtime / "ota_state.json"
        active.mkdir(parents=True)
        docs = active / "documents"
        docs.mkdir()
        (active / "metadata.yaml").write_bytes(metadata("v1"))
        (docs / "fact.md").write_text("version one", encoding="utf-8")
        graph = (Path(__file__).parents[1] / "src" / "med_agent"
                 / "knowledge_base" / "medical_graph.json").read_bytes()
        (docs / "medical_graph.json").write_bytes(graph)

        full_v2 = archive_bytes({
            "./metadata.yaml": metadata("v2"),
            "./documents/fact.md": b"version two",
            "./documents/medical_graph.json": graph,
        })
        full_v3 = archive_bytes({
            "metadata.yaml": metadata("v3"),
            "documents/fact.md": b"version three",
            "documents/medical_graph.json": graph,
        })
        delta_v3 = archive_bytes({
            "manifest.json": json.dumps({"modified": ["fact.md"]}).encode(),
            "metadata.yaml": metadata("v3"),
            "documents/fact.md": b"version three",
        })
        full_v4 = archive_bytes({
            "metadata.yaml": metadata("v4"),
            "documents/fact.md": b"invalid checksum",
        })
        malicious_v5 = archive_bytes({
            "metadata.yaml": metadata("v5"),
            "../escaped.md": b"must not escape",
        })
        packages = {"/v2.tar.gz": full_v2, "/v3.tar.gz": full_v3,
                    "/v3.delta.tar.gz": delta_v3,
                    "/v4.tar.gz": full_v4, "/v5.tar.gz": malicious_v5}
        server_state = {"version": "v2", "reports": []}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/api/v1/rag/latest":
                    version = server_state["version"]
                    full = packages[f"/{version}.tar.gz"]
                    manifest = {
                        "version": version,
                        "url": f"http://127.0.0.1:{self.server.server_port}/{version}.tar.gz",
                        "checksum": hashlib.sha256(full).hexdigest(),
                        "size": len(full),
                    }
                    if version == "v4":
                        manifest["checksum"] = "0" * 64
                    if version == "v3":
                        manifest.update({
                            "delta_url": f"http://127.0.0.1:{self.server.server_port}/v3.delta.tar.gz",
                            "delta_checksum": hashlib.sha256(delta_v3).hexdigest(),
                            "delta_size": len(delta_v3),
                        })
                    payload = json.dumps(manifest).encode()
                elif self.path in packages:
                    payload = packages[self.path]
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self):
                if self.path != "/api/v1/rag/report":
                    self.send_error(404)
                    return
                payload = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                server_state["reports"].append(json.loads(payload))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        os.environ["ROS_HOME"] = str(root)
        os.environ["ROS_DOMAIN_ID"] = str(180 + os.getpid() % 20)
        import rclpy
        from rclpy.executors import MultiThreadedExecutor
        from med_agent.ota_client_node import OTAClientNode
        from med_agent.rag_manager_node import RAGManagerNode

        rclpy.init(args=[
            "--ros-args", "-p", f"active_path:={active}",
            "-p", f"staging_path:={staging}", "-p", f"backup_dir:={backup}",
            "-p", f"local_config_path:={state_path}",
            "-p", f"cloud_base_url:=http://127.0.0.1:{server.server_port}",
            "-p", "enabled:=false", "-p", "max_retries:=1",
        ])
        manager = RAGManagerNode()
        ota = OTAClientNode()
        executor = MultiThreadedExecutor(num_threads=3)
        executor.add_node(manager)
        executor.add_node(ota)
        spin_thread = threading.Thread(target=executor.spin, daemon=True)
        spin_thread.start()
        try:
            def upgraded(version):
                return (state_path.exists()
                        and json.loads(state_path.read_text(encoding="utf-8"))
                        .get("rag_version") == version
                        and active.is_symlink()
                        and (active / "metadata.yaml").exists()
                        and len(server_state["reports"]) >= int(version[1:]) - 1)

            ota._poll_cycle()
            if not wait_for(lambda: upgraded("v2")):
                raise RuntimeError("Full OTA v2 did not complete")
            first_target = active.resolve()
            if (first_target / "documents" / "fact.md").read_text() != "version two":
                raise RuntimeError("First active KB contents are wrong")
            if not wait_for(lambda: not ota._poll_lock.locked()):
                raise RuntimeError("Full worker did not finish")

            server_state["version"] = "v3"
            ota._poll_cycle()
            if not wait_for(lambda: upgraded("v3")):
                raise RuntimeError("Delta OTA v3 did not complete")
            second_target = active.resolve()
            if not wait_for(lambda: not ota._poll_lock.locked()):
                raise RuntimeError("Delta worker did not finish")

            server_state["version"] = "v4"
            ota._poll_cycle()
            if not wait_for(lambda: not ota._poll_lock.locked()):
                raise RuntimeError("Bad-checksum worker did not finish")
            corrupt_rejected = (active.resolve() == second_target
                                and json.loads(state_path.read_text())["rag_version"] == "v3")

            server_state["version"] = "v5"
            ota._poll_cycle()
            if not wait_for(lambda: not ota._poll_lock.locked()):
                raise RuntimeError("Unsafe-archive worker did not finish")
            traversal_rejected = (active.resolve() == second_target
                                  and not (staging / "escaped.md").exists()
                                  and json.loads(state_path.read_text())["rag_version"] == "v3")
            result = {
                "full_v2": first_target != active and first_target.is_dir(),
                "delta_v3": second_target != first_target,
                "previous_active_intact": (
                    first_target / "documents" / "fact.md").read_text() == "version two",
                "current_fact": (active / "documents" / "fact.md").read_text(),
                "graph_present": (active / "documents" / "medical_graph.json").is_file(),
                "corrupt_checksum_rejected": corrupt_rejected,
                "traversal_archive_rejected": traversal_rejected,
                "reports": [item["upgrade_type"] for item in server_state["reports"]],
                "state_version": json.loads(state_path.read_text())["rag_version"],
                "isolated_runtime": str(root),
            }
            print("OTA_LOOPBACK=" + json.dumps(result, ensure_ascii=False), flush=True)
            if (not all(result[k] for k in (
                    "full_v2", "delta_v3", "previous_active_intact",
                    "graph_present", "corrupt_checksum_rejected",
                    "traversal_archive_rejected"))
                    or result["current_fact"] != "version three"
                    or result["reports"] != ["full", "delta"]):
                raise RuntimeError("OTA result failed validation")
        finally:
            executor.shutdown(timeout_sec=3)
            executor.remove_node(ota)
            executor.remove_node(manager)
            ota.destroy_node()
            manager.destroy_node()
            rclpy.try_shutdown()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    main()
