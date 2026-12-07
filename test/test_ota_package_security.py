"""Exercise OTA package validation without touching an active knowledge base."""

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import tarfile
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from med_agent.ota_client_node import OTAClientNode, _load_local_state, _save_local_state


def make_archive(path, entries):
    with tarfile.open(path, "w:gz") as archive:
        for name, payload in entries:
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))


class OtaPackageSecurityTests(unittest.TestCase):
    def test_state_write_keeps_previous_version_if_replace_fails(self):
        with tempfile.TemporaryDirectory() as root:
            state_path = Path(root) / "ota_state.json"
            _save_local_state(str(state_path), {"rag_version": "v1"})
            with patch("med_agent.ota_client_node.os.replace", side_effect=OSError("test")):
                with self.assertRaises(OSError):
                    _save_local_state(str(state_path), {"rag_version": "v2"})
            self.assertEqual(_load_local_state(str(state_path))["rag_version"], "v1")
            self.assertEqual(list(Path(root).glob(".ota_state_*")), [])

    def test_legacy_live_staging_uses_separate_candidate_root(self):
        with tempfile.TemporaryDirectory() as root:
            staging = Path(root) / "staging"
            staging.mkdir()
            active = Path(root) / "active"
            active.symlink_to(staging, target_is_directory=True)
            fake = SimpleNamespace(staging_path=str(staging), active_path=str(active))
            candidate_root = OTAClientNode._candidate_root(fake)
            self.assertEqual(candidate_root, str(staging) + "_versions")
            self.assertTrue(Path(candidate_root).is_dir())

    def test_extract_accepts_normal_relative_paths(self):
        with tempfile.TemporaryDirectory() as root:
            archive = Path(root) / "package.tar.gz"
            dest = Path(root) / "staging"
            make_archive(archive, [("./metadata.yaml", b"version: v2\n"),
                                   ("./documents/fact.md", b"fact")])
            self.assertTrue(OTAClientNode._extract(str(archive), str(dest)))
            self.assertEqual((dest / "documents" / "fact.md").read_bytes(), b"fact")

    def test_extract_rejects_traversal_and_links(self):
        with tempfile.TemporaryDirectory() as root:
            archive = Path(root) / "bad.tar.gz"
            dest = Path(root) / "staging"
            make_archive(archive, [("documents/fact.md", b"fact"),
                                   ("../outside.txt", b"escape")])
            self.assertFalse(OTAClientNode._extract(str(archive), str(dest)))
            self.assertFalse((Path(root) / "outside.txt").exists())
            self.assertFalse((dest / "documents" / "fact.md").exists())

            with tarfile.open(archive, "w:gz") as output:
                link = tarfile.TarInfo("documents/link")
                link.type = tarfile.SYMTYPE
                link.linkname = "../../outside.txt"
                output.addfile(link)
            self.assertFalse(OTAClientNode._extract(str(archive), str(dest)))

    def test_download_requires_checksum_and_restarts_ignored_range(self):
        payload = b"validated-ota-package" * 50
        digest = hashlib.sha256(payload).hexdigest()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as root:
                stage = Path(root) / "staging"
                stage.mkdir()
                logger = SimpleNamespace(info=lambda *_: None, error=lambda *_: None,
                                         warn=lambda *_: None)
                fake = SimpleNamespace(staging_path=str(stage), max_retries=1,
                                       get_logger=lambda: logger,
                                       _auth_headers=lambda extra=None: extra or {},
                                       _verify_sha256=OTAClientNode._verify_sha256)
                url = f"http://127.0.0.1:{server.server_port}/package.tar.gz"
                self.assertIsNone(OTAClientNode._download(fake, url, "", len(payload)))
                cache = Path(root) / f".ota_download_{digest}.tar.gz"
                cache.write_bytes(payload[:100])
                downloaded = OTAClientNode._download(fake, url, digest, len(payload))
                self.assertEqual(Path(downloaded).read_bytes(), payload)
        finally:
            server.shutdown()
            server.server_close()

    def test_delta_rejects_parent_path_before_staging_copy(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            active = root / "active"
            active.mkdir()
            (active / "metadata.yaml").write_text("version: v1\n", encoding="utf-8")
            staging_root = root / "staging"
            staging_root.mkdir()
            candidate = staging_root / "candidate"
            candidate.mkdir()
            archive = root / "delta.tar.gz"
            manifest = json.dumps({"added": ["../outside.md"]}).encode()
            make_archive(archive, [("manifest.json", manifest),
                                   ("metadata.yaml", b"version: v2\n")])
            logger = SimpleNamespace(info=lambda *_: None, error=lambda *_: None,
                                     warn=lambda *_: None)
            fake = SimpleNamespace(
                active_path=str(active), staging_path=str(staging_root),
                _download=lambda *_: str(archive),
                _extract=OTAClientNode._extract,
                _valid_document_path=OTAClientNode._valid_document_path,
                get_logger=lambda: logger,
            )
            self.assertFalse(OTAClientNode._try_delta_upgrade(
                fake, "v2", "http://example/delta", "unused", 0,
                str(candidate)))
            self.assertFalse((root / "outside.md").exists())
            self.assertEqual(list(candidate.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
