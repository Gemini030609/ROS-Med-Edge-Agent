#!/usr/bin/env python3
"""Black-box service regression for the C++ health analysis ROS node."""
import json
import subprocess
import sys
import time

import rclpy
from rclpy.node import Node
from interfaces.srv import HealthAnalysisSrv, HealthParse


class Probe(Node):
    def __init__(self):
        super().__init__("cpp_health_analysis_probe")
        self.parse = self.create_client(HealthParse, "/health_parse")
        self.analyze = self.create_client(HealthAnalysisSrv, "/health_analyze")

    def call(self, client, request, timeout=8.0):
        if not client.wait_for_service(timeout_sec=timeout):
            raise RuntimeError("service unavailable: " + client.srv_name)
        future = client.call_async(request)
        deadline = time.monotonic() + timeout
        while rclpy.ok() and not future.done() and time.monotonic() < deadline:
            rclpy.spin_once(self, timeout_sec=0.05)
        if not future.done():
            raise TimeoutError("service call timed out: " + client.srv_name)
        return future.result()


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: cpp_health_analysis_probe.py /path/to/health_analysis_cpp_node")
    process = subprocess.Popen([sys.argv[1]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rclpy.init()
    node = Probe()
    checks = []
    try:
        parse_cases = [
            ("血压 185/122", "blood_pressure", {"systolic": 185, "diastolic": 122}),
            ("空腹血糖 7.2 mmol/L", "blood_glucose", {"value": 7.2, "context": "fasting"}),
            ("心率 72 次/分", "heart_rate", {"heart_rate": 72}),
            ("血氧 88%", "spo2", {"value": 88}),
            ("昨晚睡了5小时，没睡好", "sleep", {"hours": 5, "quality": "poor"}),
            ("体重 68.5 公斤", "weight", {"weight_kg": 68.5}),
            ("今天散步30分钟", "exercise", {"duration_minutes": 30}),
        ]
        for text, expected_type, expected_data in parse_cases:
            request = HealthParse.Request()
            request.text = text
            response = node.call(node.parse, request)
            actual = json.loads(response.parsed_data_json)
            if not response.success or response.parsed_type != expected_type:
                raise AssertionError({"text": text, "success": response.success, "type": response.parsed_type})
            for key, value in expected_data.items():
                if actual.get(key) != value:
                    raise AssertionError({"text": text, "expected": expected_data, "actual": actual})
            checks.append("parse:" + expected_type)

        invalid = HealthParse.Request()
        invalid.text = "今天感觉还不错"
        invalid_response = node.call(node.parse, invalid)
        if invalid_response.success:
            raise AssertionError("non-metric text was incorrectly accepted")
        checks.append("parse:reject_non_metric")

        analysis_cases = [
            ("blood_pressure", {"systolic": 185, "diastolic": 122}, {}, "critical", True),
            ("blood_pressure", {"systolic": 125, "diastolic": 82}, {}, "elevated", False),
            ("blood_glucose", {"value": 7.2}, {"context": "fasting"}, "high", True),
            ("blood_glucose", {"value": 8.5}, {"context": "postprandial"}, "elevated", True),
            ("heart_rate", {"heart_rate": 72}, {}, "normal", False),
            ("spo2", {"value": 88}, {}, "critical", True),
            ("sleep", {"hours": 5, "quality": "poor"}, {}, "low", True),
        ]
        for metric, value, context, expected_status, needs_attention in analysis_cases:
            request = HealthAnalysisSrv.Request()
            request.type = metric
            request.value_json = json.dumps(value, ensure_ascii=False)
            request.context_json = json.dumps(context, ensure_ascii=False)
            response = node.call(node.analyze, request)
            if not response.success or response.status != expected_status or response.needs_attention != needs_attention:
                raise AssertionError({"metric": metric, "expected": [expected_status, needs_attention],
                                      "actual": [response.success, response.status, response.needs_attention],
                                      "message": response.message})
            checks.append("analyze:" + metric + ":" + expected_status)

        malformed = HealthAnalysisSrv.Request()
        malformed.type = "blood_pressure"
        malformed.value_json = "{bad json"
        malformed.context_json = "{}"
        if node.call(node.analyze, malformed).success:
            raise AssertionError("malformed metric JSON was incorrectly accepted")
        checks.append("analyze:reject_malformed_json")
        print(json.dumps({"status": "passed", "checks": checks}, ensure_ascii=False))
    finally:
        node.destroy_node()
        rclpy.shutdown()
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == "__main__":
    main()
