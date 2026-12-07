#!/usr/bin/env python3
"""Analyze blood glucose fluctuations from the vital_records database.

Usage:
    python3 analyze_glucose.py           # Full analysis
    python3 analyze_glucose.py --days 7  # Last 7 days only
    python3 analyze_glucose.py --summary # Brief summary only
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta

ROS_HOME = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
DB_PATH = os.path.join(ROS_HOME, "med_agent_runtime", "vital_records.db")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from med_agent.utils.vital_daemon.store import VitalStore


CONTEXT_LABELS = {
    "fasting": "空腹",
    "postprandial": "餐后",
    "preprandial": "餐前",
    "post_exercise": "运动后",
    "bedtime": "睡前",
    "casual": "随机",
}


def analyze(store, days):
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()

    conn = store._get_conn()
    try:
        print("=" * 60)
        print(f"血糖波动分析 (近{days}天)")
        print("=" * 60)

        # Overall stats
        row = conn.execute(
            """SELECT COUNT(*) as cnt,
                      ROUND(MIN(CAST(json_extract(metric_value, '$.value') AS REAL)), 1),
                      ROUND(MAX(CAST(json_extract(metric_value, '$.value') AS REAL)), 1),
                      ROUND(AVG(CAST(json_extract(metric_value, '$.value') AS REAL)), 2)
               FROM vital_records
               WHERE metric_type = 'blood_glucose' AND timestamp >= ?""",
            (cutoff,),
        ).fetchone()

        if row["cnt"] == 0:
            print("无血糖数据。")
            return

        print(f"\n测量次数:    {row['cnt']}")
        print(f"最低/最高:   {row[2]:.1f} / {row[3]:.1f} mmol/L")
        print(f"平均值:      {row[4]:.2f} mmol/L")
        print(f"波动幅度:    {row[3] - row[2]:.1f} mmol/L")

        # By context
        print("\n" + "-" * 40)
        print("按场景统计:")
        print(f"{'场景':<12} {'次数':<8} {'均值':<8} {'最低':<8} {'最高':<8}")
        print("-" * 44)
        ctx_rows = conn.execute(
            """SELECT json_extract(metric_value, '$.context') as ctx,
                      COUNT(*),
                      ROUND(AVG(CAST(json_extract(metric_value, '$.value') AS REAL)), 2),
                      ROUND(MIN(CAST(json_extract(metric_value, '$.value') AS REAL)), 1),
                      ROUND(MAX(CAST(json_extract(metric_value, '$.value') AS REAL)), 1)
               FROM vital_records
               WHERE metric_type = 'blood_glucose' AND timestamp >= ?
               GROUP BY ctx ORDER BY ctx""",
            (cutoff,),
        ).fetchall()
        for r in ctx_rows:
            label = CONTEXT_LABELS.get(r[0], r[0] or "未知")
            print(f"{label:<12} {r[1]:<8} {r[2]:<8} {r[3]:<8} {r[4]:<8}")

        # Daily fluctuation
        print("\n" + "-" * 60)
        print("每日波动:")
        print(f"{'日期':<12} {'最低':<8} {'最高':<8} {'波幅':<8} {'均值':<8} {'趋势'}")
        print("-" * 60)
        daily_rows = conn.execute(
            """SELECT date(timestamp) as day,
                      ROUND(MIN(CAST(json_extract(metric_value, '$.value') AS REAL)), 1),
                      ROUND(MAX(CAST(json_extract(metric_value, '$.value') AS REAL)), 1),
                      ROUND(MAX(CAST(json_extract(metric_value, '$.value') AS REAL)) -
                            MIN(CAST(json_extract(metric_value, '$.value') AS REAL)), 1),
                      ROUND(AVG(CAST(json_extract(metric_value, '$.value') AS REAL)), 2)
               FROM vital_records
               WHERE metric_type = 'blood_glucose' AND timestamp >= ?
               GROUP BY day ORDER BY day""",
            (cutoff,),
        ).fetchall()
        for r in daily_rows:
            day, lo, hi, amp, avg = r
            bar = "█" * min(int(amp * 2), 20)
            print(f"{day:<12} {lo:<8} {hi:<8} {amp:<8} {avg:<8} {bar}")

        # High glucose events
        print("\n" + "-" * 40)
        high_rows = conn.execute(
            """SELECT timestamp, json_extract(metric_value, '$.value'),
                      json_extract(metric_value, '$.context')
               FROM vital_records
               WHERE metric_type = 'blood_glucose' AND timestamp >= ?
                 AND CAST(json_extract(metric_value, '$.value') AS REAL) >= 9.5
               ORDER BY timestamp""",
            (cutoff,),
        ).fetchall()

        if high_rows:
            print(f"高血糖事件 (>=9.5 mmol/L): {len(high_rows)} 次")
            for r in high_rows:
                label = CONTEXT_LABELS.get(r[2], r[2] or "")
                print(f"  {r[0]}  {r[1]} mmol/L ({label})")
        else:
            print("高血糖事件 (>=9.5 mmol/L): 无")

        # Low glucose events
        low_rows = conn.execute(
            """SELECT timestamp, json_extract(metric_value, '$.value'),
                      json_extract(metric_value, '$.context')
               FROM vital_records
               WHERE metric_type = 'blood_glucose' AND timestamp >= ?
                 AND CAST(json_extract(metric_value, '$.value') AS REAL) <= 4.5
               ORDER BY timestamp""",
            (cutoff,),
        ).fetchall()

        if low_rows:
            print(f"\n低血糖事件 (<=4.5 mmol/L): {len(low_rows)} 次")
            for r in low_rows:
                label = CONTEXT_LABELS.get(r[2], r[2] or "")
                print(f"  {r[0]}  {r[1]} mmol/L ({label})")
        else:
            print("\n低血糖事件 (<=4.5 mmol/L): 无")

        # Trend: compare first half vs second half
        mid_date = (datetime.now() - timedelta(days=days // 2)).strftime("%Y-%m-%d")
        first = conn.execute(
            """SELECT ROUND(AVG(CAST(json_extract(metric_value, '$.value') AS REAL)), 2)
               FROM vital_records
               WHERE metric_type = 'blood_glucose'
                 AND timestamp >= ? AND timestamp < ?""",
            (cutoff, mid_date),
        ).fetchone()[0]
        second = conn.execute(
            """SELECT ROUND(AVG(CAST(json_extract(metric_value, '$.value') AS REAL)), 2)
               FROM vital_records
               WHERE metric_type = 'blood_glucose' AND timestamp >= ?""",
            (mid_date,),
        ).fetchone()[0]

        if first and second:
            print(f"\n趋势: 前{days//2}天均值 {first} → 后{days - days//2}天均值 {second}")
            diff = second - first
            direction = "↑ 上升" if diff > 0.3 else ("↓ 下降" if diff < -0.3 else "→ 平稳")
            print(f"变化: {diff:+.2f} mmol/L {direction}")

        # Assessment
        print("\n" + "=" * 60)
        print("综合评估:")
        avg_all = row[4]
        max_val = row[3]
        min_val = row[2]

        issues = []
        if avg_all > 7.0:
            issues.append(f"平均血糖 {avg_all:.2f} mmol/L，超过7.0目标")
        if max_val > 10.0:
            issues.append(f"餐后血糖峰值为 {max_val:.1f} mmol/L，超过10.0警戒线")
        if min_val < 4.0:
            issues.append(f"最低血糖 {min_val:.1f} mmol/L，存在低血糖风险")
        if len(high_rows) >= days // 3:
            issues.append(f"高血糖频率较高（{len(high_rows)}次/{days}天）")

        if issues:
            for i, issue in enumerate(issues, 1):
                print(f"  {i}. {issue}")
        else:
            print("  血糖控制良好。")

    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Analyze blood glucose data")
    parser.add_argument("--days", type=int, default=30, help="Days to analyze (default: 30)")
    parser.add_argument("--summary", action="store_true", help="Brief summary only")
    args = parser.parse_args()

    if not os.path.exists(DB_PATH):
        print(f"数据库不存在: {DB_PATH}")
        print("请先运行 generate_synthetic_data.py 或 record_vital.py")
        sys.exit(1)

    store = VitalStore(DB_PATH)
    analyze(store, args.days)


if __name__ == "__main__":
    main()
