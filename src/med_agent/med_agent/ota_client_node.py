#!/usr/bin/env python3
"""OTA Client ROS2 Node — polls cloud for new KB versions, downloads, verifies, triggers switch.

Flow:
  1. Poll GET /api/v1/rag/latest every N hours
  2. Compare with local version
  3a. If delta_url available → download delta patch → merge with current active → switch
  3b. Else → full download (HTTP Range) → extract to staging → switch
  4. Verify SHA256
  5. Call /rag_manager/switch ROS2 service
  6. Report new version to cloud

Usage:
    ros2 run med_agent ota_client_node
"""

import hashlib
import http.client
import json
import os
import re
import shutil
import tarfile
import tempfile
import threading
import time
import yaml
from datetime import datetime
from typing import Optional, List
from urllib.request import Request, urlopen
from urllib.error import URLError

import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from interfaces.srv import KBSwitch


ROS_HOME = os.environ.get("ROS_HOME", os.path.expanduser("~/.ros"))
RUNTIME = os.path.join(ROS_HOME, "med_agent_runtime")

DEFAULT_CLOUD_BASE = "https://your-server.com"
DEFAULT_POLL_INTERVAL_H = 6
DEFAULT_MAX_RETRIES = 3
DEFAULT_ACTIVE_PATH = os.path.join(RUNTIME, "rag_active")
DEFAULT_STAGING_PATH = os.path.join(RUNTIME, "rag_staging")
DEFAULT_LOCAL_CONFIG = os.path.join(RUNTIME, "ota_state.json")


def _load_local_state(config_path: str) -> dict:
    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"rag_version": "0.0", "last_check": "", "last_upgrade": ""}


def _save_local_state(config_path: str, state: dict):
    directory = os.path.dirname(config_path)
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".ota_state_", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, config_path)
        if hasattr(os, "O_DIRECTORY"):
            directory_fd = os.open(directory, os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class OTAClientNode(Node):
    def __init__(self):
        super().__init__("ota_client_node")

        self.declare_parameter("cloud_base_url", DEFAULT_CLOUD_BASE)
        self.declare_parameter("poll_interval_hours", DEFAULT_POLL_INTERVAL_H)
        self.declare_parameter("max_retries", DEFAULT_MAX_RETRIES)
        self.declare_parameter("active_path", DEFAULT_ACTIVE_PATH)
        self.declare_parameter("staging_path", DEFAULT_STAGING_PATH)
        self.declare_parameter("local_config_path", DEFAULT_LOCAL_CONFIG)
        self.declare_parameter("enabled", True)
        self.declare_parameter("delta_enabled", True)
        self.declare_parameter("jwt_token", "")

        self.cloud_base = self.get_parameter("cloud_base_url").value.rstrip("/")
        self.poll_interval_s = self.get_parameter("poll_interval_hours").value * 3600
        self.max_retries = self.get_parameter("max_retries").value
        self.active_path = self.get_parameter("active_path").value
        self.staging_path = self.get_parameter("staging_path").value
        self.config_path = self.get_parameter("local_config_path").value
        self.enabled = self.get_parameter("enabled").value
        self.delta_enabled = self.get_parameter("delta_enabled").value
        self.jwt_token = self.get_parameter("jwt_token").value

        os.makedirs(self.staging_path, exist_ok=True)

        self._switch_client = self.create_client(KBSwitch, "rag_manager/switch")
        self._poll_lock = threading.Lock()

        self.get_logger().info(
            f"OTAClientNode ready — poll every {self.poll_interval_s/3600:.1f}h, "
            f"cloud={self.cloud_base}")

        if self.enabled:
            # Immediate first check, then periodic
            self._check_timer = self.create_timer(10.0, self._first_check)
        else:
            self.get_logger().info("OTA client disabled — set enabled:=true to activate")

    def _auth_headers(self, extra: dict = None) -> dict:
        """Build HTTP headers with JWT token if configured."""
        headers = {"User-Agent": "MedAgent-OTA/1.0"}
        if self.jwt_token:
            headers["Authorization"] = f"Bearer {self.jwt_token}"
        if extra:
            headers.update(extra)
        return headers

    def _first_check(self):
        """Run once shortly after startup, then switch to periodic."""
        self.destroy_timer(self._check_timer)
        self._poll_cycle()
        self._check_timer = self.create_timer(self.poll_interval_s, self._poll_cycle)

    def _poll_cycle(self):
        """Main polling cycle."""
        if not self._poll_lock.acquire(blocking=False):
            self.get_logger().warn("Previous OTA check is still running")
            return
        threading.Thread(target=self._poll_worker, daemon=True).start()

    def _poll_worker(self):
        try:
            self.get_logger().debug("Polling for updates...")
            self._check_and_upgrade()
        except Exception as e:
            self.get_logger().error(f"Poll cycle error: {e}")
        finally:
            self._poll_lock.release()

    def _check_and_upgrade(self):
        """Full check-and-upgrade flow: try delta first, fall back to full download."""
        state = _load_local_state(self.config_path)
        local_version = state.get("rag_version", "0.0")

        # 1. Check latest version from cloud
        latest = self._fetch_latest()
        if latest is None:
            return

        remote_version = latest.get("version", "")
        if not isinstance(remote_version, str) or not remote_version:
            self.get_logger().warn("Cloud response missing version field")
            return

        if remote_version == local_version:
            self.get_logger().debug(f"Already at latest version {local_version}")
            state["last_check"] = datetime.now().isoformat()
            _save_local_state(self.config_path, state)
            return

        self.get_logger().info(
            f"New version available: {remote_version} (local: {local_version})")
        safe_version = re.sub(r"[^A-Za-z0-9_.-]", "_", str(remote_version))[:32]
        candidate_root = self._candidate_root()
        candidate_path = tempfile.mkdtemp(
            prefix=f"kb_{safe_version}_", dir=candidate_root)
        switched = False
        try:
            delta_url = latest.get("delta_url", "")
            delta_checksum = latest.get("delta_checksum", "")
            delta_size = latest.get("delta_size", 0)
            upgraded = False

            if self.delta_enabled and delta_url and local_version != "0.0":
                self.get_logger().info(
                    f"Trying delta upgrade: {local_version} → {remote_version}")
                upgraded = self._try_delta_upgrade(
                    remote_version, delta_url, delta_checksum, delta_size,
                    candidate_path)
                if not upgraded:
                    self.get_logger().warn(
                        "Delta upgrade failed — falling back to full download")

            if not upgraded:
                pkg_size = latest.get("size", 0)
                pkg_sha256 = latest.get("checksum", "") or latest.get("sha256", "")
                download_url = latest.get("url", "")
                if not download_url:
                    self.get_logger().error("Cloud response missing download URL")
                    return
                self.get_logger().info(f"Full download {remote_version}...")
                pkg_path = self._download(download_url, pkg_sha256, pkg_size)
                if pkg_path is None:
                    return
                for item in os.listdir(candidate_path):
                    item_path = os.path.join(candidate_path, item)
                    if os.path.isdir(item_path) and not os.path.islink(item_path):
                        shutil.rmtree(item_path)
                    else:
                        os.unlink(item_path)
                try:
                    if not self._extract(pkg_path, candidate_path):
                        self.get_logger().error("Full package extraction failed")
                        return
                finally:
                    os.unlink(pkg_path)

            if not self._staged_version_matches(candidate_path, remote_version):
                self.get_logger().error("Staged KB version does not match update manifest")
                return
            self.get_logger().info("Calling /rag_manager/switch...")
            switched = self._call_switch(candidate_path)
            if not switched:
                self.get_logger().error("Switch failed — keeping current version")
                return

            state["rag_version"] = remote_version
            state["last_upgrade"] = datetime.now().isoformat()
            state["last_check"] = datetime.now().isoformat()
            _save_local_state(self.config_path, state)
            tag = "delta" if upgraded else "full"
            self._report_upgrade(remote_version, tag)
            self._prune_candidates(candidate_root)
            self.get_logger().info(
                f"OTA upgrade complete ({tag}): {local_version} → {remote_version}")
        finally:
            if not switched and os.path.realpath(self.active_path) != candidate_path:
                shutil.rmtree(candidate_path, ignore_errors=True)

    def _candidate_root(self) -> str:
        root = self.staging_path
        active = os.path.realpath(self.active_path)
        staging = os.path.realpath(root)
        if staging == active or staging.startswith(active + os.sep):
            root += "_versions"
        os.makedirs(root, exist_ok=True)
        return root

    def _prune_candidates(self, root: str):
        active = os.path.realpath(self.active_path)
        try:
            candidates = sorted(
                (os.path.join(root, name) for name in os.listdir(root)
                 if name.startswith("kb_")
                 and os.path.isdir(os.path.join(root, name))
                 and not os.path.islink(os.path.join(root, name))),
                key=os.path.getmtime, reverse=True)
        except OSError as exc:
            self.get_logger().warn(f"Could not inspect old OTA candidates: {exc}")
            return
        for old_path in candidates[3:]:
            if os.path.realpath(old_path) != active:
                try:
                    shutil.rmtree(old_path)
                except OSError as exc:
                    self.get_logger().warn(f"Could not prune old OTA candidate: {exc}")

    @staticmethod
    def _staged_version_matches(candidate_path: str, expected_version: str) -> bool:
        metadata_path = os.path.join(candidate_path, "metadata.yaml")
        try:
            with open(metadata_path, encoding="utf-8") as stream:
                metadata = yaml.safe_load(stream)
        except (OSError, yaml.YAMLError):
            return False
        return (isinstance(metadata, dict)
                and metadata.get("version") == expected_version)

    def _try_delta_upgrade(self, target_version: str, delta_url: str,
                           delta_checksum: str, delta_size: int,
                           candidate_path: str) -> bool:
        """Download delta package and merge with current active into staging.
        Returns True on success, False on any failure (caller falls back to full)."""
        if not os.path.islink(self.active_path) and not os.path.exists(
                os.path.join(self.active_path, "metadata.yaml")):
            self.get_logger().warn("No active KB to delta from — need full download first")
            return False

        delta_path = self._download(delta_url, delta_checksum, delta_size)
        if delta_path is None:
            return False

        delta_tmp = tempfile.mkdtemp(
            prefix="rag_delta_", dir=os.path.dirname(candidate_path))
        try:
            if not self._extract(delta_path, delta_tmp):
                self.get_logger().error("Delta extraction failed")
                return False
            with open(os.path.join(delta_tmp, "manifest.json"), encoding="utf-8") as stream:
                manifest = json.load(stream)
            if not isinstance(manifest, dict):
                raise ValueError("Delta manifest must be a mapping")
            changes = {}
            for operation in ("added", "modified", "deleted"):
                names = manifest.get(operation, [])
                if (not isinstance(names, list)
                        or any(not self._valid_document_path(name) for name in names)
                        or len(names) != len(set(names))):
                    raise ValueError(f"Invalid delta {operation} paths")
                changes[operation] = names
            if len(set(changes["added"] + changes["modified"] + changes["deleted"])) != sum(
                    len(names) for names in changes.values()):
                raise ValueError("Delta path occurs in multiple operations")

            delta_docs = os.path.join(delta_tmp, "documents")
            for name in changes["added"] + changes["modified"]:
                if not os.path.isfile(os.path.join(delta_docs, name)):
                    raise ValueError(f"Delta document missing: {name}")
            meta_src = os.path.join(delta_tmp, "metadata.yaml")
            with open(meta_src, encoding="utf-8") as stream:
                metadata = yaml.safe_load(stream)
            if not isinstance(metadata, dict) or metadata.get("version") != target_version:
                raise ValueError("Delta metadata version does not match manifest")

            real_active = os.path.realpath(self.active_path)
            delta_index = os.path.join(delta_tmp, "index")
            if ((changes["added"] or changes["modified"] or changes["deleted"])
                    and os.path.isdir(os.path.join(real_active, "index"))
                    and not os.path.isdir(delta_index)):
                raise ValueError("Changed documents require a replacement index")
            if os.path.islink(candidate_path):
                raise ValueError("OTA staging path must not be a symlink")
            shutil.copytree(real_active, candidate_path, dirs_exist_ok=True)

            docs_dir = os.path.join(candidate_path, "documents")
            for name in changes["deleted"]:
                target = os.path.join(docs_dir, name)
                if os.path.isfile(target):
                    os.unlink(target)
            for name in changes["added"] + changes["modified"]:
                destination = os.path.join(docs_dir, name)
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                shutil.copy2(os.path.join(delta_docs, name), destination)

            if os.path.isdir(delta_index):
                index_dir = os.path.join(candidate_path, "index")
                if os.path.exists(index_dir):
                    shutil.rmtree(index_dir)
                shutil.copytree(delta_index, index_dir)
            shutil.copy2(meta_src, os.path.join(candidate_path, "metadata.yaml"))
            self.get_logger().info("Delta merge complete — staging ready for switch")
            return True
        except (OSError, ValueError, yaml.YAMLError, json.JSONDecodeError) as exc:
            self.get_logger().error(f"Delta upgrade rejected: {exc}")
            return False
        finally:
            shutil.rmtree(delta_tmp, ignore_errors=True)
            try:
                os.unlink(delta_path)
            except OSError:
                pass

    @staticmethod
    def _valid_document_path(name: str) -> bool:
        return (isinstance(name, str) and bool(name) and not name.startswith("/")
                and "\\" not in name
                and all(part not in ("", ".", "..") for part in name.split("/")))

    def _fetch_latest(self) -> Optional[dict]:
        """GET /api/v1/rag/latest — returns version info dict."""
        url = f"{self.cloud_base}/api/v1/rag/latest"
        try:
            req = Request(url, headers=self._auth_headers())
            with urlopen(req, timeout=30) as resp:
                if resp.status == 401:
                    self.get_logger().error("JWT authentication failed (401) — check jwt_token parameter")
                    return None
                data = json.loads(resp.read().decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("OTA manifest must be a mapping")
            return data
        except URLError as e:
            self.get_logger().error(f"Failed to fetch latest version: {e}")
            return None
        except (json.JSONDecodeError, ValueError) as e:
            self.get_logger().error(f"Invalid JSON from cloud: {e}")
            return None

    def _download(self, url: str, expected_sha256: str, total_size: int) -> Optional[str]:
        """Download package with resume support and SHA256 verification."""
        if not isinstance(expected_sha256, str) or not re.fullmatch(
                r"[0-9a-fA-F]{64}", expected_sha256):
            self.get_logger().error("OTA package requires a SHA256 checksum")
            return None
        if not isinstance(total_size, int) or total_size < 0:
            self.get_logger().error("OTA package size must be nonnegative")
            return None
        tmp_path = os.path.join(
            os.path.dirname(self.staging_path),
            f".ota_download_{expected_sha256.lower()}.tar.gz")

        if os.path.exists(tmp_path) and self._verify_sha256(
                tmp_path, expected_sha256):
            if not total_size or os.path.getsize(tmp_path) == total_size:
                self.get_logger().info("Package already downloaded and verified")
                return tmp_path

        for attempt in range(1, self.max_retries + 1):
            existing_size = os.path.getsize(tmp_path) if os.path.exists(tmp_path) else 0
            if total_size and existing_size > total_size:
                os.unlink(tmp_path)
                existing_size = 0
            try:
                extra = {}
                if existing_size > 0:
                    extra["Range"] = f"bytes={existing_size}-"
                headers = self._auth_headers(extra)

                req = Request(url, headers=headers)
                with urlopen(req, timeout=300) as resp:
                    status = resp.getcode()
                    if existing_size and status == 206:
                        content_range = resp.headers.get("Content-Range", "")
                        if not content_range.startswith(f"bytes {existing_size}-"):
                            raise ValueError("Invalid Content-Range for resumed OTA download")
                        mode = "ab"
                    elif status == 200:
                        mode = "wb"
                    else:
                        raise ValueError(f"Unexpected OTA download HTTP status {status}")
                    with open(tmp_path, mode) as f:
                        while True:
                            chunk = resp.read(1024 * 1024)  # 1MB chunks
                            if not chunk:
                                break
                            f.write(chunk)
            except (URLError, OSError, ValueError, http.client.IncompleteRead) as e:
                self.get_logger().error(f"Download attempt {attempt}/{self.max_retries}: {e}")
                if attempt == self.max_retries:
                    return None
                time.sleep(2 ** attempt)
                continue

            dl_size = os.path.getsize(tmp_path)
            self.get_logger().info(
                f"Downloaded {dl_size/1024/1024:.1f}MB / {total_size/1024/1024:.1f}MB")

            if (not total_size or dl_size == total_size) and self._verify_sha256(
                    tmp_path, expected_sha256):
                self.get_logger().info("SHA256 verification passed")
                return tmp_path
            else:
                self.get_logger().warn(
                    f"SHA256 mismatch, retrying ({attempt}/{self.max_retries})...")
                if not total_size or dl_size >= total_size:
                    os.unlink(tmp_path)
                time.sleep(2)

        return None

    @staticmethod
    def _verify_sha256(file_path: str, expected: str) -> bool:
        if not expected:
            return False
        sha = hashlib.sha256()
        with open(file_path, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                sha.update(chunk)
        actual = sha.hexdigest()
        return actual == expected.lower()

    @staticmethod
    def _extract(tar_path: str, dest: str) -> bool:
        try:
            if os.path.islink(dest):
                return False
            os.makedirs(dest, exist_ok=True)
            root = os.path.realpath(dest)
            with tarfile.open(tar_path, "r:gz") as tar:
                members = tar.getmembers()
                targets = []
                seen = set()
                for member in members:
                    name = member.name.rstrip("/")
                    while name.startswith("./"):
                        name = name[2:]
                    if name in ("", ".") and member.isdir():
                        continue
                    parts = name.split("/")
                    if (not name or name.startswith("/") or "\\" in name
                            or any(part in ("", ".", "..") for part in parts)
                            or not (member.isdir() or member.isfile())):
                        return False
                    target = os.path.realpath(os.path.join(root, *parts))
                    if os.path.commonpath((root, target)) != root or target in seen:
                        return False
                    seen.add(target)
                    targets.append((member, target))
                for member, target in targets:
                    if member.isdir():
                        os.makedirs(target, exist_ok=True)
                    else:
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        source = tar.extractfile(member)
                        if source is None:
                            return False
                        with source, open(target, "wb") as output:
                            shutil.copyfileobj(source, output)
            return True
        except (OSError, tarfile.TarError, ValueError):
            return False

    def _call_switch(self, new_kb_path: str) -> bool:
        """Call /rag_manager/switch ROS2 service."""
        if not self._switch_client.wait_for_service(timeout_sec=5.0):
            self.get_logger().error("Switch service not available")
            return False

        req = KBSwitch.Request()
        req.new_kb_path = new_kb_path

        future = self._switch_client.call_async(req)
        completed = threading.Event()
        future.add_done_callback(lambda _: completed.set())
        if not completed.wait(60.0):
            self.get_logger().error("Switch service call timed out")
            return False
        try:
            result = future.result()
        except Exception as exc:
            self.get_logger().error(f"Switch service call failed: {exc}")
            return False
        if result.success:
            self.get_logger().info(f"Switch OK: {result.message}")
            return True
        else:
            self.get_logger().error(f"Switch failed: {result.message}")
            return False

    def _report_upgrade(self, version: str, upgrade_type: str = "full"):
        """POST /api/v1/rag/report — notify cloud of upgrade (best-effort)."""
        url = f"{self.cloud_base}/api/v1/rag/report"
        try:
            payload = json.dumps({
                "device_id": os.uname().nodename,
                "version": version,
                "upgrade_type": upgrade_type,
                "timestamp": datetime.now().isoformat(),
            }).encode("utf-8")
            req = Request(url, data=payload,
                          headers=self._auth_headers({"Content-Type": "application/json"}))
            with urlopen(req, timeout=15) as resp:
                pass
        except Exception as e:
            self.get_logger().debug(f"Upgrade report failed (non-fatal): {e}")


def main(args=None):
    rclpy.init(args=args)
    node = OTAClientNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
