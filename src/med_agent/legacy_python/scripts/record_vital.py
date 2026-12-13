#!/usr/bin/env python3
"""Record a vital sign entry from conversation input.

Usage:
    python3 record_vital.py blood_glucose --value 6.8 --context fasting --notes "用户说早上空腹血糖偏高"
    python3 record_vital.py blood_glucose --value 8.5 --context postprandial
    python3 record_vital.py blood_pressure --systolic 132 --diastolic 82
    python3 record_vital.py heart_rate --value 75
"""

import argparse
import json
import os
import sys
from datetime import datetime

ROS_HOME = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
DB_PATH = os.path.join(ROS_HOME, "med_agent_runtime", "vital_records.db")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from med_agent.utils.vital_daemon.store import VitalStore


def record_glucose(store, args):
    context = args.context or "casual"
    value = float(args.value)

    status = "normal"
    level = 0
    attention = 0

    if context == "fasting":
        status = "elevated" if value > 7.0 else ("low" if value < 3.9 else "normal")
        attention = 1 if value > 7.0 else 0
    elif context in ("postprandial", "post_meal"):
        status = "elevated" if value > 10.0 else ("normal" if value <= 7.8 else "elevated")
        attention = 1 if value > 10.0 else 0
    else:
        status = "low" if value < 3.9 else ("elevated" if value > 10.0 else "normal")
        attention = 1 if value > 10.0 or value < 3.9 else 0

    metric_value = {"value": value}
    if context:
        metric_value["context"] = context

    record = {
        "timestamp": args.timestamp or datetime.now().isoformat(),
        "source": "conversation",
        "device_id": args.device or "user_reported",
        "metric_type": "blood_glucose",
        "metric_value": json.dumps(metric_value, ensure_ascii=False),
        "unit": "mmol/L",
        "analysis_status": status,
        "analysis_level": level if status == "normal" else (1 if status == "elevated" else 2),
        "needs_attention": attention,
        "raw_text": args.notes or f"用户对话中提及血糖: {value} mmol/L",
    }

    row_id = store.insert(record)
    print(f"已记录血糖: {value} mmol/L ({context}) → ID={row_id}, status={status}")
    return row_id


def record_blood_pressure(store, args):
    systolic = int(args.systolic)
    diastolic = int(args.diastolic)

    if systolic >= 140 or diastolic >= 90:
        status = "high_stage1"
    elif systolic >= 130 or diastolic >= 85:
        status = "elevated"
    else:
        status = "normal"

    metric_value = {"systolic": systolic, "diastolic": diastolic}

    record = {
        "timestamp": args.timestamp or datetime.now().isoformat(),
        "source": "conversation",
        "device_id": args.device or "user_reported",
        "metric_type": "blood_pressure",
        "metric_value": json.dumps(metric_value),
        "unit": "mmHg",
        "analysis_status": status,
        "analysis_level": 1 if status == "elevated" else (2 if "stage" in status else 0),
        "needs_attention": 1 if systolic >= 140 else 0,
        "raw_text": args.notes or f"用户对话中提及血压: {systolic}/{diastolic} mmHg",
    }

    row_id = store.insert(record)
    print(f"已记录血压: {systolic}/{diastolic} mmHg → ID={row_id}, status={status}")
    return row_id


def record_heart_rate(store, args):
    hr = int(args.value)
    status = "normal" if 60 <= hr <= 100 else ("high" if hr > 100 else "low")
    attention = 1 if hr > 100 or hr < 50 else 0

    record = {
        "timestamp": args.timestamp or datetime.now().isoformat(),
        "source": "conversation",
        "device_id": args.device or "user_reported",
        "metric_type": "heart_rate",
        "metric_value": json.dumps({"heart_rate": hr}),
        "unit": "bpm",
        "analysis_status": status,
        "analysis_level": 1 if status != "normal" else 0,
        "needs_attention": attention,
        "raw_text": args.notes or f"用户对话中提及心率: {hr} bpm",
    }

    row_id = store.insert(record)
    print(f"已记录心率: {hr} bpm → ID={row_id}, status={status}")
    return row_id


def main():
    parser = argparse.ArgumentParser(description="Record a vital sign from conversation")
    subparsers = parser.add_subparsers(dest="metric", required=True)

    # blood_glucose
    bg = subparsers.add_parser("blood_glucose", help="Record blood glucose")
    bg.add_argument("--value", required=True, type=float, help="Glucose value in mmol/L")
    bg.add_argument("--context", default="casual",
                    choices=["fasting", "postprandial", "preprandial", "post_exercise", "bedtime", "casual"],
                    help="Measurement context")
    bg.add_argument("--notes", help="Additional notes")
    bg.add_argument("--timestamp", help="ISO timestamp (default: now)")
    bg.add_argument("--device", help="Device ID")

    # blood_pressure
    bp = subparsers.add_parser("blood_pressure", help="Record blood pressure")
    bp.add_argument("--systolic", required=True, type=int)
    bp.add_argument("--diastolic", required=True, type=int)
    bp.add_argument("--notes", help="Additional notes")
    bp.add_argument("--timestamp", help="ISO timestamp (default: now)")
    bp.add_argument("--device", help="Device ID")

    # heart_rate
    hr = subparsers.add_parser("heart_rate", help="Record heart rate")
    hr.add_argument("--value", required=True, type=int, help="Heart rate in bpm")
    hr.add_argument("--notes", help="Additional notes")
    hr.add_argument("--timestamp", help="ISO timestamp (default: now)")
    hr.add_argument("--device", help="Device ID")

    args = parser.parse_args()

    store = VitalStore(DB_PATH)

    if args.metric == "blood_glucose":
        record_glucose(store, args)
    elif args.metric == "blood_pressure":
        record_blood_pressure(store, args)
    elif args.metric == "heart_rate":
        record_heart_rate(store, args)


if __name__ == "__main__":
    main()
