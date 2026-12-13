#!/usr/bin/env python3
"""Generate 7 days of synthetic health data for a mild diabetic patient.

Usage:
    python3 generate_synthetic_data.py
"""

import json
import os
import random
import sqlite3
from datetime import datetime, timedelta

random.seed(42)

# ---- Config ----
ROS_HOME = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
VITAL_DB = os.path.join(ROS_HOME, "med_agent_runtime", "vital_records.db")
SKIN_DB = os.path.join(ROS_HOME, "med_agent_runtime", "skin_records.db")
USER_PROFILE = os.path.join(ROS_HOME, "med_agent_runtime", "long_memory", "profiles", "user_profile.json")

START_DATE = datetime(2026, 4, 22)  # 30 days ago
END_DATE = datetime(2026, 5, 22)     # today


def generate_vitals():
    """Generate 7 days of vital signs for mild diabetic patient."""
    records = []
    date = START_DATE

    while date <= END_DATE:
        day_str = date.strftime("%Y-%m-%d")

        # ---- Morning (07:00) - Fasting blood glucose ----
        fasting_glucose = round(random.gauss(6.8, 0.3), 1)
        fasting_glucose = max(5.5, min(7.5, fasting_glucose))

        records.append({
            "timestamp": f"{day_str}T07:00:00",
            "source": "ble",
            "device_id": "abbott_freestyle",
            "metric_type": "blood_glucose",
            "metric_value": json.dumps({"value": fasting_glucose, "context": "fasting"}),
            "unit": "mmol/L",
            "analysis_status": "elevated" if fasting_glucose > 7.0 else "normal",
            "analysis_level": 2 if fasting_glucose > 7.0 else 0,
            "needs_attention": 1 if fasting_glucose > 7.0 else 0,
        })

        # ---- Morning (07:05) - Blood pressure ----
        systolic = round(random.gauss(132, 4))
        diastolic = round(random.gauss(82, 3))
        systolic = max(115, min(145, systolic))
        diastolic = max(70, min(90, diastolic))

        bp_status = "normal"
        if systolic >= 140 or diastolic >= 90:
            bp_status = "high_stage1"
        elif systolic >= 130 or diastolic >= 85:
            bp_status = "elevated"

        records.append({
            "timestamp": f"{day_str}T07:05:00",
            "source": "ble",
            "device_id": "omron_hem7320",
            "metric_type": "blood_pressure",
            "metric_value": json.dumps({"systolic": systolic, "diastolic": diastolic}),
            "unit": "mmHg",
            "analysis_status": bp_status,
            "analysis_level": 1 if bp_status == "elevated" else 2 if "stage1" in bp_status else 0,
            "needs_attention": 1 if systolic >= 140 else 0,
        })

        # ---- Morning (07:10) - Heart rate ----
        hr = round(random.gauss(72, 5))
        hr = max(58, min(88, hr))
        records.append({
            "timestamp": f"{day_str}T07:10:00",
            "source": "ble",
            "device_id": "xiaomi_band8",
            "metric_type": "heart_rate",
            "metric_value": json.dumps({"heart_rate": hr}),
            "unit": "bpm",
            "analysis_status": "normal",
            "analysis_level": 0,
            "needs_attention": 0,
        })

        # ---- After breakfast (09:30) - Postprandial glucose ----
        post_breakfast = round(random.gauss(8.5, 0.8), 1)
        post_breakfast = max(6.5, min(10.5, post_breakfast))

        records.append({
            "timestamp": f"{day_str}T09:30:00",
            "source": "ble",
            "device_id": "abbott_freestyle",
            "metric_type": "blood_glucose",
            "metric_value": json.dumps({"value": post_breakfast, "context": "postprandial"}),
            "unit": "mmol/L",
            "analysis_status": "elevated" if post_breakfast > 7.8 else "normal",
            "analysis_level": 2 if post_breakfast > 7.8 else 0,
            "needs_attention": 1 if post_breakfast > 9.0 else 0,
        })

        # ---- Pre-lunch (12:00) ----
        pre_lunch = round(random.gauss(6.2, 0.5), 1)
        pre_lunch = max(5.0, min(7.5, pre_lunch))

        records.append({
            "timestamp": f"{day_str}T12:00:00",
            "source": "ble",
            "device_id": "abbott_freestyle",
            "metric_type": "blood_glucose",
            "metric_value": json.dumps({"value": pre_lunch, "context": "preprandial"}),
            "unit": "mmol/L",
            "analysis_status": "elevated" if pre_lunch > 7.0 else "normal",
            "analysis_level": 1 if pre_lunch > 7.0 else 0,
            "needs_attention": 0,
        })

        # ---- Post-lunch (14:00) ----
        post_lunch = round(random.gauss(8.8, 1.0), 1)
        post_lunch = max(6.5, min(11.0, post_lunch))

        records.append({
            "timestamp": f"{day_str}T14:00:00",
            "source": "ble",
            "device_id": "abbott_freestyle",
            "metric_type": "blood_glucose",
            "metric_value": json.dumps({"value": post_lunch, "context": "postprandial"}),
            "unit": "mmol/L",
            "analysis_status": "elevated" if post_lunch > 7.8 else "normal",
            "analysis_level": 2 if post_lunch > 7.8 else 0,
            "needs_attention": 1 if post_lunch > 9.5 else 0,
        })

        # ---- Afternoon exercise (varies 16:00-17:30) ----
        exercise_min = random.choice([25, 30, 35, 40, 45])
        intensity = random.choice(["moderate", "moderate", "moderate", "brisk"])

        records.append({
            "timestamp": f"{day_str}T17:00:00",
            "source": "ble",
            "device_id": "xiaomi_band8",
            "metric_type": "exercise",
            "metric_value": json.dumps({"duration_minutes": exercise_min, "intensity": intensity}),
            "unit": "min",
            "analysis_status": "normal",
            "analysis_level": 0,
            "needs_attention": 0,
        })

        # ---- Post-exercise glucose (17:45) ----
        post_exercise = round(random.gauss(5.8, 0.5), 1)
        post_exercise = max(4.5, min(7.0, post_exercise))

        records.append({
            "timestamp": f"{day_str}T17:45:00",
            "source": "ble",
            "device_id": "abbott_freestyle",
            "metric_type": "blood_glucose",
            "metric_value": json.dumps({"value": post_exercise, "context": "post_exercise"}),
            "unit": "mmol/L",
            "analysis_status": "normal",
            "analysis_level": 0,
            "needs_attention": 0,
        })

        # ---- Pre-dinner (18:30) ----
        pre_dinner = round(random.gauss(5.8, 0.5), 1)
        pre_dinner = max(4.5, min(7.0, pre_dinner))

        records.append({
            "timestamp": f"{day_str}T18:30:00",
            "source": "ble",
            "device_id": "abbott_freestyle",
            "metric_type": "blood_glucose",
            "metric_value": json.dumps({"value": pre_dinner, "context": "preprandial"}),
            "unit": "mmol/L",
            "analysis_status": "normal",
            "analysis_level": 0,
            "needs_attention": 0,
        })

        # ---- Post-dinner (21:00) ----
        post_dinner = round(random.gauss(8.2, 0.9), 1)
        post_dinner = max(6.0, min(10.5, post_dinner))

        records.append({
            "timestamp": f"{day_str}T21:00:00",
            "source": "ble",
            "device_id": "abbott_freestyle",
            "metric_type": "blood_glucose",
            "metric_value": json.dumps({"value": post_dinner, "context": "postprandial"}),
            "unit": "mmol/L",
            "analysis_status": "elevated" if post_dinner > 7.8 else "normal",
            "analysis_level": 2 if post_dinner > 7.8 else 0,
            "needs_attention": 1 if post_dinner > 9.0 else 0,
        })

        # ---- Bedtime (23:00) ----
        bedtime_glucose = round(random.gauss(6.5, 0.5), 1)
        bedtime_glucose = max(5.0, min(8.0, bedtime_glucose))

        records.append({
            "timestamp": f"{day_str}T23:00:00",
            "source": "ble",
            "device_id": "abbott_freestyle",
            "metric_type": "blood_glucose",
            "metric_value": json.dumps({"value": bedtime_glucose, "context": "bedtime"}),
            "unit": "mmol/L",
            "analysis_status": "elevated" if bedtime_glucose > 7.0 else "normal",
            "analysis_level": 1 if bedtime_glucose > 7.0 else 0,
            "needs_attention": 0,
        })

        # ---- Sleep ----
        sleep_hours = round(random.gauss(7.5, 0.5), 1)
        sleep_hours = max(6.5, min(8.5, sleep_hours))
        quality = random.choice(["good", "good", "good", "fair"])

        records.append({
            "timestamp": f"{day_str}T22:30:00",
            "source": "ble",
            "device_id": "xiaomi_band8",
            "metric_type": "sleep",
            "metric_value": json.dumps({"hours": sleep_hours, "quality": quality}),
            "unit": "hours",
            "analysis_status": "normal",
            "analysis_level": 0,
            "needs_attention": 0,
        })

        date += timedelta(days=1)

    return records


def generate_skin_records():
    """Generate daily skin observations showing improving acne."""
    records = []

    # Acne is gradually improving over 7 days
    skin_states = [
        {  # Day 1 (May 11)
            "timestamp": "2026-05-11T08:30:00",
            "body_part": "面部",
            "description": (
                "额头及两颊可见多处闭合性粉刺（闭口），约8-10个，直径1-2mm，肤色。"
                "右侧面颊有3个炎性痤疮，直径约3-5mm，呈红色，轻度肿胀。"
                "颏部有2处陈旧痘印，呈淡褐色，直径约3mm。"
                "T区轻度假光，毛孔略粗大。整体皮肤无溃破、无渗出。"
            ),
            "color_desc": "炎性痤疮呈红色，痘印淡褐色，闭口肤色",
            "size_desc": "闭口1-2mm，痤疮3-5mm，痘印约3mm",
            "shape_desc": "闭口圆形凸起，痤疮不规则隆起，痘印扁平",
            "risk_flags": [],
            "risk_level": "low",
        },
        {  # Day 2
            "timestamp": "2026-05-12T08:15:00",
            "body_part": "面部",
            "description": (
                "闭口数量略有减少，约7-9个，主要分布于额头。"
                "右侧面颊炎性痤疮3个，仍呈红色，肿胀较昨日轻微减轻。"
                "颏部陈旧痘印2处，颜色较昨日稍浅。T区仍有轻度假光。"
            ),
            "color_desc": "痤疮红色，痘印淡褐色略减淡",
            "size_desc": "闭口1-2mm，痤疮3-5mm",
            "shape_desc": "同前日，肿胀轻微减轻",
            "risk_flags": [],
            "risk_level": "low",
        },
        {  # Day 3
            "timestamp": "2026-05-13T08:20:00",
            "body_part": "面部",
            "description": (
                "闭口数量继续减少，约6-8个。右侧面颊炎性痤疮2个（其中1个已干涸结痂），"
                "余1个呈淡红色，肿胀明显减轻。颏部痘印持续减淡，呈浅褐色。"
                "额头新出现1个微小红点，不排除新生闭口。"
                "T区油光减轻，使用控油产品后改善。"
            ),
            "color_desc": "痤疮淡红，痘印浅褐色，新红点微红",
            "size_desc": "结痂痤疮约2mm，余1个约3mm",
            "shape_desc": "1个痤疮已结痂扁平化",
            "risk_flags": [],
            "risk_level": "low",
        },
        {  # Day 4
            "timestamp": "2026-05-14T08:25:00",
            "body_part": "面部",
            "description": (
                "闭口约5-7个，持续减少。右侧面颊炎性痤疮全部结痂，无新发炎性病灶。"
                "颏部痘印进一步减淡，接近肤色。额头新生红点已消退。"
                "T区油光控制良好。整体肤色均匀度改善。"
            ),
            "color_desc": "痤疮结痂呈暗红色，痘印浅褐接近肤色",
            "size_desc": "结痂约2mm，痘印约2mm",
            "shape_desc": "全部扁平化结痂，无新发隆起",
            "risk_flags": [],
            "risk_level": "low",
        },
        {  # Day 5
            "timestamp": "2026-05-15T08:10:00",
            "body_part": "面部",
            "description": (
                "闭口约4-6个，主要残留于额头两侧。面颊痤疮结痂全部脱落，"
                "留淡粉色新生皮肤，无凹陷性瘢痕。颏部痘印几乎不可见。"
                "T区状态良好，整体皮肤光滑度提升。运动后出汗量适中。"
            ),
            "color_desc": "新生皮肤淡粉色，痘印已不明显",
            "size_desc": "闭口1mm，新生皮肤区域约3mm",
            "shape_desc": "结痂脱落后皮肤平整，无明显瘢痕",
            "risk_flags": [],
            "risk_level": "low",
        },
        {  # Day 6
            "timestamp": "2026-05-16T08:30:00",
            "body_part": "面部",
            "description": (
                "闭口约3-5个，持续减少趋势。面颊新生皮肤粉色减淡，接近正常肤色。"
                "颏部痘印完全消退。整体肤质改善明显——光滑度、均匀度均优于前几日。"
                "鼻翼两侧轻度假光，属正常范围。"
            ),
            "color_desc": "新生皮肤浅粉色接近正常，整体肤色均匀",
            "size_desc": "闭口1mm，恢复区域边缘模糊",
            "shape_desc": "恢复区域平整光滑",
            "risk_flags": [],
            "risk_level": "low",
        },
        {  # Day 7 (today, May 18)
            "timestamp": "2026-05-18T08:15:00",
            "body_part": "面部",
            "description": (
                "闭口约2-3个，主要残留于额头边缘，数量显著减少。"
                "面颊完全恢复，新生皮肤与周围肤色一致，无瘢痕无色素沉着。"
                "颏部光滑，无痘印残留。T区控油良好。"
                "整体皮肤状况较7天前显著改善——闭口减少约70%，炎性痤疮全部消退，"
                "痘印基本消失，肤质光滑度和均匀度明显提升。"
            ),
            "color_desc": "恢复区域肤色均匀正常，无色素沉着",
            "size_desc": "残余闭口1mm，恢复区域已不可辨识",
            "shape_desc": "面部皮肤整体平整光滑",
            "risk_flags": [],
            "risk_level": "low",
        },
    ]

    return skin_states


def write_vitals_to_db(records):
    """Insert vital records into SQLite."""
    os.makedirs(os.path.dirname(VITAL_DB), exist_ok=True)
    conn = sqlite3.connect(VITAL_DB)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS vital_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'sensor',
            device_id TEXT DEFAULT '',
            metric_type TEXT NOT NULL,
            metric_value TEXT NOT NULL,
            unit TEXT DEFAULT '',
            analysis_status TEXT DEFAULT '',
            analysis_level INTEGER DEFAULT 0,
            needs_attention INTEGER DEFAULT 0,
            raw_text TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now','localtime'))
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vital_timestamp ON vital_records(timestamp)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vital_type ON vital_records(metric_type, timestamp)")

    for r in records:
        conn.execute(
            "INSERT INTO vital_records "
            "(timestamp, source, device_id, metric_type, metric_value, unit, "
            "analysis_status, analysis_level, needs_attention) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (r["timestamp"], r["source"], r["device_id"], r["metric_type"],
             r["metric_value"], r["unit"], r["analysis_status"],
             r["analysis_level"], r["needs_attention"])
        )
    conn.commit()
    conn.close()
    return len(records)


def write_skin_to_db(records):
    """Insert skin records into SQLite."""
    os.makedirs(os.path.dirname(SKIN_DB), exist_ok=True)
    conn = sqlite3.connect(SKIN_DB)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS skin_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            body_part TEXT NOT NULL,
            image_path TEXT DEFAULT '',
            description TEXT DEFAULT '',
            color_desc TEXT DEFAULT '',
            size_desc TEXT DEFAULT '',
            shape_desc TEXT DEFAULT '',
            risk_flags TEXT DEFAULT '[]',
            risk_level TEXT DEFAULT 'low',
            embedding_text TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now','localtime'))
        )
    """)
    for r in records:
        conn.execute(
            "INSERT INTO skin_records "
            "(timestamp, body_part, description, color_desc, size_desc, shape_desc, "
            "risk_flags, risk_level) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (r["timestamp"], r["body_part"], r["description"],
             r["color_desc"], r["size_desc"], r["shape_desc"],
             json.dumps(r["risk_flags"]), r["risk_level"])
        )
    conn.commit()
    conn.close()
    return len(records)


def write_user_profile():
    """Create a user profile for mild diabetic patient."""
    os.makedirs(os.path.dirname(USER_PROFILE), exist_ok=True)
    profile = {
        "name": "李明",
        "age": 34,
        "gender": "男",
        "health_conditions": ["2型糖尿病（轻度）", "空腹血糖偏高"],
        "allergies": ["青霉素"],
        "medications": [
            {"name": "盐酸二甲双胍", "dose": "500mg", "frequency": "每日2次", "timing": "早晚餐后"},
        ],
        "goals": ["控制空腹血糖<6.5", "每周运动≥150分钟", "改善面部皮肤状况"],
        "habits": {
            "sleep": "23:00-06:30，约7.5小时",
            "diet": "低GI饮食，少油少糖，每日蔬菜≥300g",
            "exercise": "每日快走30-45分钟",
            "smoking": "不吸烟",
            "alcohol": "偶尔少量红酒",
        },
        "notes": (
            "患者生活方式较为规律。血糖受饮食和运动影响波动明显——"
            "餐后血糖升高至8-10mmol/L，运动后降至5-7mmol/L。"
            "近期面部痤疮正在恢复中，使用外用维A酸乳膏配合控油护肤品。"
        ),
    }
    with open(USER_PROFILE, "w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    print("Generating synthetic health data...")

    # Vitals
    vitals = generate_vitals()
    n = write_vitals_to_db(vitals)
    print(f"  ✅ {n} vital sign records → {VITAL_DB}")

    # Breakdown
    by_type = {}
    for v in vitals:
        by_type[v["metric_type"]] = by_type.get(v["metric_type"], 0) + 1
    for t, c in sorted(by_type.items()):
        print(f"      {t}: {c} records")

    # Skin
    skin = generate_skin_records()
    n2 = write_skin_to_db(skin)
    print(f"  ✅ {n2} skin observation records → {SKIN_DB}")

    # Profile
    write_user_profile()
    print(f"  ✅ User profile → {USER_PROFILE}")
    print(f"\n  Patient: 李明, 34M, mild T2DM")
    print(f"  Glucose: fasting ~6.8, postprandial ~8.5, post-exercise ~5.8")
    print(f"  Skin:   acne improving over 7 days (closed comedones + inflammatory)")
    print(f"  Meds:    metformin 500mg BID")
    print(f"\nDone! Now run: ros2 run med_agent agent_node")
