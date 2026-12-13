#!/usr/bin/env python3
"""Simulate multiple virtual sensors publishing to /vital_sign_raw.

Each sensor is a thread that periodically generates realistic data and
publishes it via a shared ROS2 publisher.

Scenario — a 62-year-old user with mild hypertension and prediabetes:
    - BLE blood pressure cuff:  every 10s (normally daily, accelerated for demo)
    - BLE glucose monitor:      every 12s
    - Smartwatch HR + SpO2:     every 3s
    - Smart scale (weight):     every 20s
    - Sleep tracker:            once per run (simulated morning sync)
    - Exercise tracker:         once per run

Usage:
    ros2 run med_agent simulate_vital
    ros2 run med_agent simulate_vital -- --duration 120  --accelerated
"""

import argparse
import json
import math
import os
import random
import signal
import sys
import threading
import time
from datetime import datetime, timedelta

_ROS_AVAILABLE = False
try:
    import rclpy
    from std_msgs.msg import String

    _ROS_AVAILABLE = True
except ImportError:
    pass

# ---- simulation profiles ----

class SensorProfile:
    """Generates realistic vital sign values with bounded random walk."""

    def __init__(self, name: str, initial: dict, walk_std: dict, bounds: dict, unit: str = ""):
        self.name = name
        self.state = dict(initial)
        self.walk_std = dict(walk_std)
        self.bounds = dict(bounds)
        self.unit = unit

    def tick(self) -> dict:
        for key in self.state:
            step = random.gauss(0, self.walk_std.get(key, 1.0))
            self.state[key] += step
            lo, hi = self.bounds.get(key, (0, 999))
            self.state[key] = max(lo, min(hi, self.state[key]))
            if isinstance(self.state[key], float):
                self.state[key] = round(self.state[key], 1)
        return dict(self.state)


# ---- predefined sensor profiles ----

def _make_bp_profile():
    return SensorProfile(
        name="BLE血压计 (Omron HEM-7320)",
        initial={"systolic": 142, "diastolic": 88},
        walk_std={"systolic": 3.0, "diastolic": 2.0},
        bounds={"systolic": (105, 190), "diastolic": (60, 120)},
        unit="mmHg",
    )


def _make_glucose_profile():
    return SensorProfile(
        name="BLE血糖仪 (Abbott Freestyle)",
        initial={"value": 6.8},
        walk_std={"value": 0.3},
        bounds={"value": (4.0, 13.0)},
        unit="mmol/L",
    )


def _make_hr_profile():
    return SensorProfile(
        name="Smartwatch HR (Xiaomi Band 8)",
        initial={"heart_rate": 78},
        walk_std={"heart_rate": 3.0},
        bounds={"heart_rate": (55, 120)},
        unit="bpm",
    )


def _make_spo2_profile():
    return SensorProfile(
        name="Smartwatch SpO2",
        initial={"value": 97},
        walk_std={"value": 1.0},
        bounds={"value": (93, 100)},
        unit="%",
    )


def _make_temp_profile():
    return SensorProfile(
        name="体温计 (Braun IRT6520)",
        initial={"value": 36.6},
        walk_std={"value": 0.15},
        bounds={"value": (36.0, 38.5)},
        unit="celsius",
    )


# ---- sensor threads ----

class SensorThread(threading.Thread):
    def __init__(self, profile: SensorProfile, metric_type: str, interval: float,
                 publisher, device_id: str, logger=None):
        super().__init__(daemon=True)
        self.profile = profile
        self.metric_type = metric_type
        self.interval = interval
        self.publisher = publisher
        self.device_id = device_id
        self.logger = logger
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.is_set():
            value = self.profile.tick()
            payload = {
                "timestamp": datetime.now().isoformat(),
                "source": "ble",
                "device_id": self.device_id,
                "type": self.metric_type,
                "value": value,
                "unit": self.profile.unit,
            }
            self._publish(payload)
            time.sleep(self.interval)

    def _publish(self, payload: dict):
        msg = String(data=json.dumps(payload, ensure_ascii=False))
        if self.publisher is not None:
            self.publisher.publish(msg)
            tag = f"[{self.profile.name}] → /vital_sign_raw"
        else:
            tag = f"[{self.profile.name}] DRY-RUN"

        value_str = json.dumps(payload["value"], ensure_ascii=False)
        print(f"  {tag}\n    {self.metric_type}: {value_str}")


class OneShotPublisher:
    """Publish a single record (used for sleep / weight / exercise)."""

    def __init__(self, publisher=None):
        self.publisher = publisher

    def send(self, metric_type: str, value: dict, source: str = "ble",
             device_id: str = "", unit: str = ""):
        payload = {
            "timestamp": datetime.now().isoformat(),
            "source": source,
            "device_id": device_id,
            "type": metric_type,
            "value": value,
            "unit": unit,
        }
        msg = String(data=json.dumps(payload, ensure_ascii=False))
        if self.publisher:
            self.publisher.publish(msg)
            tag = f"[{device_id or source}] → /vital_sign_raw"
        else:
            tag = f"[{device_id or source}] DRY-RUN"
        value_str = json.dumps(payload["value"], ensure_ascii=False)
        print(f"  {tag}\n    {metric_type}: {value_str}")


# ---- main ----

def main(args=None):
    parser = argparse.ArgumentParser(description="Simulate multi-sensor vital sign data")
    parser.add_argument("--duration", "-d", type=int, default=60,
                        help="Simulation duration in seconds (default 60)")
    parser.add_argument("--accelerated", action="store_true",
                        help="Use sub-second intervals (VERY fast, for quick testing)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print to console only, do NOT publish via ROS2")
    opts = parser.parse_args(args)

    if not _ROS_AVAILABLE and not opts.dry_run:
        print("[WARN] ROS2 (rclpy) not available, falling back to dry-run mode.")
        print("       Install ROS2 and source setup.bash, or use --dry-run explicitly.\n")
        opts.dry_run = True

    # ---- sensor definitions ----
    if opts.accelerated:
        sensors = [
            ("blood_pressure", _make_bp_profile(), 0.5, "omron_hem7320"),
            ("blood_glucose", _make_glucose_profile(), 0.6, "abbott_freestyle"),
            ("heart_rate", _make_hr_profile(), 0.2, "xiaomi_band8"),
            ("spo2", _make_spo2_profile(), 0.3, "xiaomi_band8"),
            ("temperature", _make_temp_profile(), 0.7, "braun_irt6520"),
        ]
    else:
        sensors = [
            ("blood_pressure", _make_bp_profile(), 10.0, "omron_hem7320"),
            ("blood_glucose", _make_glucose_profile(), 12.0, "abbott_freestyle"),
            ("heart_rate", _make_hr_profile(), 3.0, "xiaomi_band8"),
            ("spo2", _make_spo2_profile(), 5.0, "xiaomi_band8"),
            ("temperature", _make_temp_profile(), 15.0, "braun_irt6520"),
        ]

    publisher = None
    node = None
    executor = None

    if not opts.dry_run:
        rclpy.init(args=sys.argv[:1])
        node = rclpy.create_node("vital_simulator")
        publisher = node.create_publisher(String, "/vital_sign_raw", 10)
        print("ROS2 publisher ready on /vital_sign_raw\n")

    print("=" * 60)
    print("  Med-Agent Vital Sign Simulator")
    print(f"  Duration: {opts.duration}s | {'ACCELERATED' if opts.accelerated else 'NORMAL'} mode")
    print(f"  Sensors:  {len(sensors)} active | Mode: {'DRY-RUN' if opts.dry_run else 'ROS2 LIVE'}")
    print("=" * 60)
    print()

    threads = []
    for metric_type, profile, interval, device_id in sensors:
        t = SensorThread(profile, metric_type, interval, publisher, device_id)
        threads.append(t)
        print(f"  [{profile.name}] → {metric_type} every {interval}s")

    # one-shot records
    one_shot = OneShotPublisher(publisher)
    one_shot.send("sleep", {"hours": 6.5, "quality": "poor"}, source="ble", device_id="xiaomi_band8", unit="hours")
    one_shot.send("weight", {"weight_kg": 73.2}, source="ble", device_id="xiaomi_scale2", unit="kg")
    one_shot.send("exercise", {"duration_minutes": 25, "intensity": "low"}, source="ble", device_id="xiaomi_band8", unit="min")

    print(f"\n  >> Simulation running for {opts.duration}s... (Ctrl+C to stop early)\n")

    for t in threads:
        t.start()

    start = time.time()

    def _shutdown(sig=None, frame=None):
        for t in threads:
            t.stop()
        if node:
            node.destroy_node()
        if _ROS_AVAILABLE and rclpy.ok():
            rclpy.shutdown()
        print("\nSimulation stopped.")

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        while time.time() - start < opts.duration:
            if not opts.dry_run and rclpy.ok():
                rclpy.spin_once(node, timeout_sec=0.1)
            remaining = opts.duration - int(time.time() - start)
            if remaining > 0 and int(remaining) % 10 == 0:
                sys.stdout.write(f"\r  ... {remaining}s remaining   ")
                sys.stdout.flush()
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        _shutdown()

    print("\nDone. All sensor data has been published to /vital_sign_raw.")
    print("Run 'vital-input summary' to see what was stored in SQLite.")


if __name__ == "__main__":
    main()
