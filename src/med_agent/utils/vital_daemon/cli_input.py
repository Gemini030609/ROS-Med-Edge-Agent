"""CLI tool to manually record vital signs. Publishes to /vital_sign_raw via ROS2.

Usage examples:
    vital-input bp 135 85
    vital-input glucose 6.5 fasting
    vital-input heartrate 72
    vital-input temperature 37.1
    vital-input spo2 98
    vital-input sleep 7.5 good
    vital-input weight 70
    vital-input exercise 30 moderate
    vital-input query --type blood_pressure --days 7
    vital-input summary --days 30
"""

import argparse
import json
import os
import sys
from datetime import datetime


def _build_payload(args) -> dict:
    metric_type = args.metric_type

    if metric_type in ("bp", "blood_pressure"):
        if len(args.values) < 2:
            raise SystemExit("blood_pressure needs: systolic diastolic [device_id]")
        return {
            "type": "blood_pressure",
            "value": {"systolic": int(args.values[0]), "diastolic": int(args.values[1])},
            "unit": "mmHg",
        }

    if metric_type in ("glucose", "blood_glucose"):
        if not args.values:
            raise SystemExit("blood_glucose needs: value [context: fasting/postprandial/random]")
        context = args.values[1] if len(args.values) > 1 else "random"
        return {
            "type": "blood_glucose",
            "value": {"value": float(args.values[0]), "context": context},
            "unit": "mmol/L",
        }

    if metric_type in ("hr", "heartrate", "heart_rate"):
        if not args.values:
            raise SystemExit("heart_rate needs: value")
        return {"type": "heart_rate", "value": {"heart_rate": int(args.values[0])}, "unit": "bpm"}

    if metric_type in ("temp", "temperature"):
        if not args.values:
            raise SystemExit("temperature needs: value [unit: celsius/fahrenheit]")
        unit = "celsius"
        if len(args.values) > 1 and args.values[1].lower() == "fahrenheit":
            unit = "fahrenheit"
        return {"type": "temperature", "value": {"value": float(args.values[0]), "unit": unit}}

    if metric_type in ("spo2", "oxygen"):
        if not args.values:
            raise SystemExit("spo2 needs: value")
        return {"type": "spo2", "value": {"value": int(args.values[0])}, "unit": "%"}

    if metric_type == "sleep":
        if not args.values:
            raise SystemExit("sleep needs: hours [quality: good/poor/unknown]")
        quality = args.values[1] if len(args.values) > 1 else "unknown"
        return {"type": "sleep", "value": {"hours": float(args.values[0]), "quality": quality}}

    if metric_type == "weight":
        if not args.values:
            raise SystemExit("weight needs: value_kg")
        return {"type": "weight", "value": {"weight_kg": float(args.values[0])}, "unit": "kg"}

    if metric_type == "exercise":
        if not args.values:
            raise SystemExit("exercise needs: minutes [intensity: low/moderate/high]")
        intensity = args.values[1] if len(args.values) > 1 else "moderate"
        return {"type": "exercise", "value": {"duration_minutes": int(args.values[0]), "intensity": intensity}}

    raise SystemExit(f"Unknown metric_type: {metric_type}")


def _cmd_publish(args):
    payload = _build_payload(args)
    payload.setdefault("timestamp", datetime.now().isoformat())
    payload.setdefault("source", "cli")
    payload.setdefault("device_id", args.device or "")

    ros_enabled = args.ros
    if ros_enabled:
        import rclpy
        from std_msgs.msg import String

        rclpy.init(args=sys.argv[:1])
        node = rclpy.create_node("vital_input_cli")

        msg = String(data=json.dumps(payload, ensure_ascii=False))
        pub = node.create_publisher(String, "/vital_sign_raw", 10)

        node.get_logger().info(f"Publishing: {msg.data}")
        pub.publish(msg)

        rclpy.spin_once(node, timeout_sec=1.0)
        node.destroy_node()
        rclpy.shutdown()
        print("Published to /vital_sign_raw")
    else:
        from .store import VitalStore
        from .normalizer import VitalNormalizer

        ros_home = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
        db_path = os.path.join(ros_home, "med_agent_runtime", "vital_records.db")

        normalizer = VitalNormalizer()
        store = VitalStore(db_path)

        record, err = normalizer.normalize(payload)
        if err:
            raise SystemExit(f"ERROR: {err}")

        try:
            from utils.health_analysis import HealthAnalysisEngine

            engine = HealthAnalysisEngine()
            result = engine.analyze(record["metric_type"], record["metric_value"])
            record["analysis_status"] = result.status.value
            record["analysis_level"] = result.level
            record["needs_attention"] = int(result.needs_attention)
        except Exception:
            pass

        row_id = store.insert(record)
        status_str = record.get("analysis_status") or "stored"
        print(f"Row {row_id}: {record['metric_type']} — {status_str}")
        print(f"  Payload: {json.dumps(payload, ensure_ascii=False)}")


def _cmd_query(args):
    ros_home = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
    db_path = os.path.join(ros_home, "med_agent_runtime", "vital_records.db")

    from .store import VitalStore

    store = VitalStore(db_path)

    date_from = None
    date_to = None
    if args.days:
        from datetime import timedelta

        date_from = (datetime.now() - timedelta(days=args.days)).isoformat()

    rows = store.query(
        metric_type=args.type or None,
        date_from=date_from,
        date_to=date_to,
        limit=args.limit,
    )

    if not rows:
        print("No records found.")
        return

    print(f"{'id':<6} {'timestamp':<22} {'type':<18} {'source':<8} {'value'}")
    print("-" * 100)
    for r in rows:
        val = r["metric_value"]
        try:
            val = json.dumps(json.loads(val), ensure_ascii=False)
        except Exception:
            pass
        status_mark = "⚠" if r["needs_attention"] else " "
        print(f"{r['id']:<6} {r['timestamp']:<22} {r['metric_type']:<18} {r['source']:<8} [{status_mark}] {val}")


def _cmd_summary(args):
    ros_home = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
    db_path = os.path.join(ros_home, "med_agent_runtime", "vital_records.db")

    from .store import VitalStore

    store = VitalStore(db_path)
    summary = store.get_summary(days=args.days)

    print(f"Vital Records Summary (last {summary['days']} days)")
    print(f"  Total records: {summary['total_records']}")
    print(f"  Needs attention: {summary['attention_count']}")
    print()
    print("  By type:")
    for item in summary["by_type"]:
        print(f"    {item['metric_type']:<18} count={item['cnt']:<4} latest={item['latest']}")


def main():
    parser = argparse.ArgumentParser(description="Record and query vital signs locally or via ROS2.")
    sub = parser.add_subparsers(dest="command")

    # ---- publish ----
    pub_parser = sub.add_parser("publish", aliases=["pub", "p"], help="Publish a vital sign record")
    pub_parser.add_argument("metric_type", help="Type: bp, glucose, heartrate, temperature, spo2, sleep, weight, exercise")
    pub_parser.add_argument("values", nargs="*", help="Values for the metric type")
    pub_parser.add_argument("--device", "-d", default="", help="Device ID")
    pub_parser.add_argument("--ros", action="store_true", help="Publish via ROS2 instead of writing directly")
    pub_parser.set_defaults(func=_cmd_publish)

    # ---- query ----
    q_parser = sub.add_parser("query", aliases=["q"], help="Query stored vital records")
    q_parser.add_argument("--type", "-t", help="Filter by metric type")
    q_parser.add_argument("--days", "-d", type=int, default=30, help="Lookback in days")
    q_parser.add_argument("--limit", "-n", type=int, default=50, help="Max records")
    q_parser.set_defaults(func=_cmd_query)

    # ---- summary ----
    s_parser = sub.add_parser("summary", aliases=["s"], help="Show summary statistics")
    s_parser.add_argument("--days", "-d", type=int, default=30, help="Lookback in days")
    s_parser.set_defaults(func=_cmd_summary)

    args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        return

    args.func(args)


if __name__ == "__main__":
    main()
