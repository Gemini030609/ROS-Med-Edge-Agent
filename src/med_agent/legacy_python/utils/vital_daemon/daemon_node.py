"""ROS2 daemon node that receives vital signs, normalizes them, and stores to SQLite."""

import json
import os
import sys
import traceback
from typing import Dict

import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from std_msgs.msg import String
from interfaces.msg import HealthAnalysisResult

from .store import VitalStore
from .normalizer import VitalNormalizer


class VitalDaemonNode(Node):
    def __init__(self):
        super().__init__("vital_daemon")

        self.declare_parameter("db_path", "")
        db_path = self.get_parameter("db_path").get_parameter_value().string_value
        if not db_path:
            ros_home = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
            db_path = os.path.join(ros_home, "med_agent_runtime", "vital_records.db")

        self.normalizer = VitalNormalizer()
        self.store = VitalStore(db_path)
        self.get_logger().info(f"VitalStore ready: {db_path}")

        self._health_engine = None
        try:
            from utils.health_analysis import HealthAnalysisEngine
            from ament_index_python.packages import get_package_share_directory

            pkg_share = get_package_share_directory("med_agent")
            rules_path = os.path.join(pkg_share, "config", "health_rules.yaml")
            if not os.path.exists(rules_path):
                rules_path = self.declare_parameter("rules_path", "").get_parameter_value().string_value
            self._health_engine = HealthAnalysisEngine(rules_path=rules_path if os.path.exists(rules_path) else None)
            self.get_logger().info("HealthAnalysisEngine loaded for daemon")
        except Exception as exc:
            self.get_logger().warn(f"No HealthAnalysisEngine (analysis disabled): {exc}")

        self._setup_communication()

    def _setup_communication(self):
        self.create_subscription(String, "/vital_sign_raw", self._on_raw_vital, 30)
        self._result_pub = self.create_publisher(HealthAnalysisResult, "/vital_sign_stored", 10)
        self._status_pub = self.create_publisher(String, "/vital_sign_status", 10)

        self.get_logger().info(
            "VitalDaemonNode ready — listening on /vital_sign_raw, "
            "publishing results to /vital_sign_stored"
        )

    def _on_raw_vital(self, msg: String):
        self.get_logger().debug(f"Raw vital received: {msg.data[:200]}")

        try:
            raw = json.loads(msg.data)
        except json.JSONDecodeError:
            self.get_logger().error(f"Invalid JSON on /vital_sign_raw: {msg.data[:120]}")
            return

        record, err = self.normalizer.normalize(raw)
        if err:
            self.get_logger().error(f"Normalization failed: {err} — raw={msg.data[:120]}")
            return

        self._run_analysis(record)
        row_id = self.store.insert(record)

        self.get_logger().info(
            f"Stored row {row_id}: type={record['metric_type']} "
            f"source={record['source']} status={record['analysis_status']}"
        )

        self._publish_result(record)
        self._publish_status(record, row_id)

    def _run_analysis(self, record: Dict):
        if self._health_engine is None:
            return

        metric_type = record["metric_type"]
        value = record["metric_value"]
        if isinstance(value, str):
            value = json.loads(value)

        try:
            result = self._health_engine.analyze(metric_type, value)
            record["analysis_status"] = result.status.value
            record["analysis_level"] = result.level
            record["needs_attention"] = int(result.needs_attention)
        except Exception:
            pass

    def _publish_result(self, record: Dict):
        msg = HealthAnalysisResult()
        msg.type = record["metric_type"]
        msg.status = record.get("analysis_status", "")
        msg.level = record.get("analysis_level", 0)
        msg.needs_attention = bool(record.get("needs_attention", 0))
        msg.description = record.get("analysis_status", "")
        msg.metrics_json = json.dumps(record["metric_value"], ensure_ascii=False) if isinstance(record["metric_value"], dict) else str(record["metric_value"])
        self._result_pub.publish(msg)

    def _publish_status(self, record: Dict, row_id: int):
        status = {
            "row_id": row_id,
            "metric_type": record["metric_type"],
            "status": record.get("analysis_status", "stored"),
        }
        self._status_pub.publish(String(data=json.dumps(status, ensure_ascii=False)))


def main(args=None):
    rclpy.init(args=args)
    node = VitalDaemonNode()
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
