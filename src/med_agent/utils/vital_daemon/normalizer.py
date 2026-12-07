"""Normalize raw vital-sign inputs to the standard record format."""

import json
from datetime import datetime
from typing import Any, Dict, Optional, Tuple


_VALID_TYPES = {
    "blood_pressure",
    "blood_glucose",
    "heart_rate",
    "temperature",
    "spo2",
    "sleep",
    "weight",
    "exercise",
    "medication",
}


def _validate_range(value: float, low: float, high: float) -> Optional[str]:
    if value < low or value > high:
        return f"value {value} out of range [{low}, {high}]"
    return None


class VitalNormalizer:
    def __init__(self):
        pass

    def normalize(self, raw: Dict[str, Any]) -> Tuple[Optional[Dict], Optional[str]]:
        """Return (normalized_record, error_message)."""
        metric_type = raw.get("type") or raw.get("metric_type", "")
        if not metric_type:
            return None, "missing metric_type"
        if metric_type not in _VALID_TYPES:
            return None, f"unknown metric_type: {metric_type}"

        handler = getattr(self, f"_norm_{metric_type}", None)
        if handler is None:
            return None, f"no normalizer for: {metric_type}"

        cleaned, err = handler(raw)
        if err:
            return None, err

        record = {
            "timestamp": raw.get("timestamp", datetime.now().isoformat()),
            "source": raw.get("source", "unknown"),
            "device_id": raw.get("device_id", ""),
            "metric_type": metric_type,
            "metric_value": cleaned,
            "unit": raw.get("unit", ""),
            "analysis_status": "",
            "analysis_level": 0,
            "needs_attention": 0,
            "raw_text": raw.get("raw_text", ""),
        }
        return record, None

    # ---- per-type normalizers ----

    def _norm_blood_pressure(self, raw: Dict) -> Tuple[Dict, Optional[str]]:
        val = raw.get("value") or raw.get("metric_value") or {}
        if isinstance(val, str):
            val = json.loads(val)
        systolic = int(val.get("systolic", 0))
        diastolic = int(val.get("diastolic", 0))
        if err := _validate_range(systolic, 60, 250):
            return {}, err
        if err := _validate_range(diastolic, 30, 150):
            return {}, err
        return {"systolic": systolic, "diastolic": diastolic}, None

    def _norm_blood_glucose(self, raw: Dict) -> Tuple[Dict, Optional[str]]:
        val = raw.get("value") or raw.get("metric_value") or {}
        if isinstance(val, str):
            val = json.loads(val)
        if isinstance(val, (int, float)):
            val = {"value": float(val)}
        glucose = float(val.get("value", 0))
        context = val.get("context", "random")
        if err := _validate_range(glucose, 1.0, 35.0):
            return {}, err
        return {"value": glucose, "context": context}, None

    def _norm_heart_rate(self, raw: Dict) -> Tuple[Dict, Optional[str]]:
        val = raw.get("value") or raw.get("metric_value") or {}
        if isinstance(val, str):
            val = json.loads(val)
        if isinstance(val, (int, float)):
            val = {"heart_rate": int(val)}
        hr = int(val.get("heart_rate", 0))
        if err := _validate_range(hr, 30, 220):
            return {}, err
        return {"heart_rate": hr}, None

    def _norm_temperature(self, raw: Dict) -> Tuple[Dict, Optional[str]]:
        val = raw.get("value") or raw.get("metric_value") or {}
        if isinstance(val, str):
            val = json.loads(val)
        if isinstance(val, (int, float)):
            val = {"value": float(val), "unit": "celsius"}
        temp = float(val.get("value", 0))
        unit = val.get("unit", "celsius")
        if err := _validate_range(temp, 34.0, 43.0):
            return {}, err
        return {"value": temp, "unit": unit}, None

    def _norm_spo2(self, raw: Dict) -> Tuple[Dict, Optional[str]]:
        val = raw.get("value") or raw.get("metric_value") or {}
        if isinstance(val, str):
            val = json.loads(val)
        if isinstance(val, (int, float)):
            val = {"value": int(val)}
        spo2 = int(val.get("value", 0))
        if err := _validate_range(spo2, 50, 100):
            return {}, err
        return {"value": spo2}, None

    def _norm_sleep(self, raw: Dict) -> Tuple[Dict, Optional[str]]:
        val = raw.get("value") or raw.get("metric_value") or {}
        if isinstance(val, str):
            val = json.loads(val)
        hours = float(val.get("hours", 0))
        quality = val.get("quality", "unknown")
        if err := _validate_range(hours, 0, 24):
            return {}, err
        return {"hours": hours, "quality": quality}, None

    def _norm_weight(self, raw: Dict) -> Tuple[Dict, Optional[str]]:
        val = raw.get("value") or raw.get("metric_value") or {}
        if isinstance(val, str):
            val = json.loads(val)
        if isinstance(val, (int, float)):
            val = {"weight_kg": float(val)}
        kg = float(val.get("weight_kg", 0))
        if err := _validate_range(kg, 20, 300):
            return {}, err
        return {"weight_kg": kg}, None

    def _norm_exercise(self, raw: Dict) -> Tuple[Dict, Optional[str]]:
        val = raw.get("value") or raw.get("metric_value") or {}
        if isinstance(val, str):
            val = json.loads(val)
        minutes = int(val.get("duration_minutes", val.get("steps", 0)))
        intensity = val.get("intensity", "moderate")
        return {"duration_minutes": minutes, "intensity": intensity}, None

    def _norm_medication(self, raw: Dict) -> Tuple[Dict, Optional[str]]:
        val = raw.get("value") or raw.get("metric_value") or {}
        if isinstance(val, str):
            val = json.loads(val)
        if isinstance(val, dict) and "name" in val:
            val = [val]
        if not isinstance(val, list):
            val = []
        return {"medications": val}, None
