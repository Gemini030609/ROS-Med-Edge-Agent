#!/usr/bin/env python3
"""RAG Manager ROS2 Node — manages active/staging KB directories with atomic hot-switch.

Provides /rag_manager/switch service for the OTA client to trigger upgrades.
Implements pre-validation, symlink-based atomic switch, test-query, and auto-rollback.

Usage:
    ros2 run med_agent rag_manager_node
"""

import json
import os
import shutil
import sqlite3
import time
import yaml
from datetime import datetime
from pathlib import Path
from typing import Optional

import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from std_msgs.msg import String
from interfaces.srv import KBSwitch

from utils.rag.knowledge_base import KnowledgeBase


DEFAULT_ACTIVE_PATH = os.path.join(
    os.environ.get("ROS_HOME", os.path.expanduser("~/.ros")),
    "med_agent_runtime", "rag_active")
DEFAULT_STAGING_PATH = os.path.join(
    os.environ.get("ROS_HOME", os.path.expanduser("~/.ros")),
    "med_agent_runtime", "rag_staging")
DEFAULT_BACKUP_DIR = os.path.join(
    os.environ.get("ROS_HOME", os.path.expanduser("~/.ros")),
    "med_agent_runtime", "rag_backups")
MAX_BACKUPS = 3


class RAGManagerNode(Node):
    def __init__(self):
        super().__init__("rag_manager_node")

        self.declare_parameter("active_path", DEFAULT_ACTIVE_PATH)
        self.declare_parameter("staging_path", DEFAULT_STAGING_PATH)
        self.declare_parameter("backup_dir", DEFAULT_BACKUP_DIR)
        self.declare_parameter("max_backups", MAX_BACKUPS)
        self.declare_parameter("rag_top_k", 3)

        self.active_path = self.get_parameter("active_path").value
        self.staging_path = self.get_parameter("staging_path").value
        self.backup_dir = self.get_parameter("backup_dir").value
        self.max_backups = self.get_parameter("max_backups").value
        self.rag_top_k = self.get_parameter("rag_top_k").value
        self.validation_index = os.path.join(
            os.path.dirname(self.active_path), "rag_manager_validation_index")

        os.makedirs(self.active_path, exist_ok=True)
        os.makedirs(self.staging_path, exist_ok=True)
        os.makedirs(self.backup_dir, exist_ok=True)

        # In-memory KB instance
        self.kb: Optional[KnowledgeBase] = None
        self.paused = False

        # Load active KB if it has a metadata.yaml (already initialized)
        metadata_file = os.path.join(self.active_path, "metadata.yaml")
        if os.path.exists(metadata_file):
            self._load_kb(self.active_path)
            self.get_logger().info(f"Loaded active KB from {self.active_path}")
        else:
            self.get_logger().warn(
                f"No metadata.yaml in {self.active_path} — KB not loaded. "
                "Run init or wait for first OTA upgrade.")

        # ROS2 service + status topic
        self.srv = self.create_service(KBSwitch, "rag_manager/switch", self._switch_cb)
        self._status_pub = self.create_publisher(String, "/rag_manager/status", 10)
        self.get_logger().info("RAGManagerNode ready — /rag_manager/switch service available")

    def _load_kb(self, path: str):
        # The Agent owns the active Milvus Lite file. Verify documents with an
        # independent lexical index so the manager cannot lock out live queries.
        self.kb = None
        if os.path.isdir(self.validation_index):
            shutil.rmtree(self.validation_index)
        persist_dir = self.validation_index
        kb_dir = os.path.join(path, "documents")
        os.makedirs(persist_dir, exist_ok=True)
        os.makedirs(kb_dir, exist_ok=True)

        self.kb = KnowledgeBase(
            kb_dir=kb_dir,
            persist_dir=persist_dir,
            top_k=self.rag_top_k,
            logger=self.get_logger(),
            backend="lexical",
        )
        self.kb.init()

        # Build only if documents exist
        if os.path.isdir(kb_dir) and os.listdir(kb_dir):
            self.kb.build()
        else:
            self.get_logger().warn(f"No documents found in {kb_dir}, KB built empty")

    def _switch_cb(self, request, response):
        new_path = request.new_kb_path
        self.get_logger().info(f"Switch requested → {new_path}")

        active_real = os.path.realpath(self.active_path)
        new_real = os.path.realpath(new_path)
        if (not os.path.isabs(new_path) or new_real == active_real
                or new_real.startswith(active_real + os.sep)):
            response.success = False
            response.message = "KB switch target must be an independent absolute directory"
            return response

        # 1. Pre-validate new KB
        if not self._validate_kb(new_path):
            response.success = False
            response.message = "Pre-validation failed — new KB is invalid or incompatible"
            self.get_logger().error(response.message)
            return response

        # 2. Check disk space (need at least 2x new package size)
        if not self._check_disk_space(new_path):
            response.success = False
            response.message = "Insufficient disk space for switch"
            self.get_logger().error(response.message)
            return response

        # 3. Pause queries
        self.paused = True
        switch_start = time.time()

        # 4. Backup current active
        active_is_directory = (os.path.isdir(self.active_path)
                               and not os.path.islink(self.active_path))
        old_backup = None
        if active_is_directory:
            version = self._read_version(self.active_path)
            old_backup = os.path.join(
                self.backup_dir, f"rag_backup_{version}_{time.time_ns()}")
        elif os.path.lexists(self.active_path):
            old_backup = self._backup_current()
            if old_backup is None:
                self.paused = False
                response.success = False
                response.message = "Current KB backup failed; switch aborted"
                return response

        # 5. Atomic symlink switch
        tmp_link = self.active_path + ".tmp"
        created_tmp_link = False
        try:
            if os.path.lexists(tmp_link):
                raise FileExistsError(f"Pending KB switch path exists: {tmp_link}")
            os.symlink(new_path, tmp_link)
            created_tmp_link = True
            if active_is_directory:
                os.rename(self.active_path, old_backup)
            os.replace(tmp_link, self.active_path)
        except OSError as e:
            if created_tmp_link and os.path.islink(tmp_link):
                os.unlink(tmp_link)
            if active_is_directory and os.path.isdir(old_backup) and not os.path.lexists(self.active_path):
                os.rename(old_backup, self.active_path)
            self.paused = False
            response.success = False
            response.message = f"Symlink switch failed: {e}"
            self.get_logger().error(response.message)
            return response

        # 6. Reload KB into memory
        try:
            self._load_kb(new_path)
        except Exception as e:
            self.get_logger().error(f"Reload failed, rolling back: {e}")
            self._rollback(old_backup)
            self.paused = False
            response.success = False
            response.message = f"KB reload failed, rolled back: {e}"
            return response

        # 7. Test query
        if not self._test_query():
            self.get_logger().error("Test query failed, rolling back")
            self._rollback(old_backup)
            self.paused = False
            response.success = False
            response.message = "Test query failed, rolled back to previous version"
            return response

        # 8. Resume queries
        self.paused = False
        elapsed_ms = (time.time() - switch_start) * 1000
        self.get_logger().info(f"Switch complete in {elapsed_ms:.1f}ms")

        # 9. Cleanup old backups beyond max
        self._cleanup_old_backups()

        # 10. Read new version
        version = self._read_version(new_path)

        response.success = True
        response.message = f"Switched to version {version} ({elapsed_ms:.0f}ms)"

        # 11. Publish status so AgentNode can reload
        self._status_pub.publish(String(data=json.dumps({
            "status": "switched",
            "version": version,
            "path": new_path,
        })))

        return response

    def _validate_kb(self, path: str) -> bool:
        """Pre-validate a KB package before switching."""
        metadata_file = os.path.join(path, "metadata.yaml")
        if not os.path.exists(metadata_file):
            self.get_logger().error(f"metadata.yaml not found in {path}")
            return False

        try:
            with open(metadata_file, "r", encoding="utf-8") as f:
                metadata = yaml.safe_load(f)
        except Exception as e:
            self.get_logger().error(f"Failed to parse metadata.yaml: {e}")
            return False

        if not isinstance(metadata, dict):
            self.get_logger().error("metadata.yaml must contain a mapping")
            return False

        required_fields = ["version", "embedding_model", "embedding_dimension"]
        for field in required_fields:
            if field not in metadata:
                self.get_logger().error(f"metadata.yaml missing required field: {field}")
                return False

        # Check embedding dimension compatibility
        expected_dim = metadata.get("embedding_dimension", 384)
        if expected_dim != 384:
            self.get_logger().error(
                f"Embedding dimension mismatch: expected 384, got {expected_dim}")
            return False

        # Check the vector index without starting a second Milvus Lite server.
        # Opening it with MilvusClient can retain the file lock after close(),
        # preventing the Agent from using the new index after a hot switch.
        index_dir = os.path.join(path, "index")
        if os.path.isdir(index_dir):
            db_file = os.path.join(index_dir, "milvus_lite.db")
            if os.path.exists(db_file):
                connection = None
                try:
                    uri = Path(db_file).resolve().as_uri() + "?mode=ro"
                    connection = sqlite3.connect(uri, uri=True)
                    integrity = connection.execute("PRAGMA quick_check").fetchone()
                    tables = connection.execute(
                        "SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()
                    if integrity != ("ok",) or not tables or tables[0] == 0:
                        raise ValueError("Milvus SQLite index failed integrity/schema check")
                    self.get_logger().info(
                        f"Milvus SQLite index validated: {tables[0]} table(s)")
                except (sqlite3.DatabaseError, OSError, ValueError) as e:
                    self.get_logger().error(f"Failed to validate Milvus index: {e}")
                    return False
                finally:
                    if connection is not None:
                        connection.close()
            else:
                self.get_logger().warn(f"No milvus_lite.db found in {index_dir}")

        self.get_logger().info(f"KB validation passed: version={metadata.get('version')}")
        return True

    def _check_disk_space(self, new_path: str) -> bool:
        """Check remaining disk space is at least 2x the new package size."""
        try:
            total_size = 0
            for root, _, files in os.walk(new_path):
                for f in files:
                    fp = os.path.join(root, f)
                    if os.path.isfile(fp):
                        total_size += os.path.getsize(fp)

            stat = os.statvfs(self.active_path)
            free = stat.f_frsize * stat.f_bavail
            needed = total_size * 2

            if free < needed:
                self.get_logger().error(
                    f"Disk space insufficient: free={free/1024/1024:.0f}MB, "
                    f"need={needed/1024/1024:.0f}MB")
                return False
            return True
        except Exception as e:
            self.get_logger().warn(f"Disk check failed, proceeding anyway: {e}")
            return True

    def _backup_current(self) -> Optional[str]:
        """Backup current active KB. Returns backup path."""
        try:
            real_path = os.path.realpath(self.active_path)
            version = self._read_version(real_path)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_name = f"rag_backup_{version}_{ts}"
            backup_path = os.path.join(self.backup_dir, backup_name)

            shutil.copytree(real_path, backup_path, symlinks=True)
            self.get_logger().info(f"Backed up {version} to {backup_path}")
            return backup_path
        except Exception as e:
            self.get_logger().warn(f"Backup failed (non-fatal): {e}")
            return None

    def _rollback(self, backup_path: Optional[str]):
        """Rollback to a previous backup."""
        self.get_logger().warn(f"Rolling back to {backup_path}")
        if os.path.islink(self.active_path):
            os.unlink(self.active_path)
        if backup_path and os.path.exists(backup_path):
            try:
                os.symlink(backup_path, self.active_path)
                self._load_kb(backup_path)
                self.get_logger().info("Rollback complete")
            except Exception as e:
                self.get_logger().error(f"Rollback failed: {e}")
        else:
            self.get_logger().error("No backup available for rollback")

    def _test_query(self) -> bool:
        """Send a test query to verify the new KB works."""
        if self.kb is None:
            return False
        try:
            results = self.kb.search("高血压", top_k=1)
            if results and len(results) > 0:
                content = results[0].get("content", "")
                self.get_logger().info(f"Test query OK — {len(content)} chars returned")
                return True
            else:
                self.get_logger().warn("Test query returned no results")
                # Allow empty results — KB might be valid but have no match
                return True
        except Exception as e:
            self.get_logger().error(f"Test query failed: {e}")
            return False

    def _read_version(self, path: str) -> str:
        metadata_file = os.path.join(path, "metadata.yaml")
        if os.path.exists(metadata_file):
            try:
                with open(metadata_file, "r", encoding="utf-8") as f:
                    metadata = yaml.safe_load(f)
                return str(metadata.get("version", "unknown"))
            except Exception:
                pass
        return "unknown"

    def _cleanup_old_backups(self):
        """Keep only the latest N backups."""
        try:
            backups = sorted(
                [d for d in os.listdir(self.backup_dir)
                 if os.path.isdir(os.path.join(self.backup_dir, d))],
                reverse=True)
            for old in backups[self.max_backups:]:
                old_path = os.path.join(self.backup_dir, old)
                shutil.rmtree(old_path, ignore_errors=True)
                self.get_logger().info(f"Cleaned up old backup: {old}")
        except Exception as e:
            self.get_logger().warn(f"Backup cleanup failed: {e}")


def main(args=None):
    rclpy.init(args=args)
    node = RAGManagerNode()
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
