import sqlite3
import json
import os
import threading
from datetime import datetime, date, timedelta
from typing import Dict, List, Optional, Any


CREATE_TABLE_SQL = """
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
);
"""

CREATE_INDEXES_SQL = [
    "CREATE INDEX IF NOT EXISTS idx_vital_timestamp ON vital_records(timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_vital_type ON vital_records(metric_type, timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_vital_source ON vital_records(source);",
    "CREATE INDEX IF NOT EXISTS idx_vital_attention ON vital_records(needs_attention, timestamp);",
]


class VitalStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(db_path) if os.path.dirname(db_path) else '.', exist_ok=True)
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._lock:
            conn = self._get_conn()
            try:
                conn.execute(CREATE_TABLE_SQL)
                for idx_sql in CREATE_INDEXES_SQL:
                    conn.execute(idx_sql)
                conn.commit()
            finally:
                conn.close()

    def insert(self, record: Dict[str, Any]) -> int:
        metric_value = record.get("metric_value", {})
        if isinstance(metric_value, dict):
            metric_value = json.dumps(metric_value, ensure_ascii=False)

        with self._lock:
            conn = self._get_conn()
            try:
                cursor = conn.execute(
                    """INSERT INTO vital_records (timestamp, source, device_id, metric_type,
                       metric_value, unit, analysis_status, analysis_level,
                       needs_attention, raw_text)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        record.get("timestamp", datetime.now().isoformat()),
                        record.get("source", "unknown"),
                        record.get("device_id", ""),
                        record.get("metric_type", ""),
                        metric_value,
                        record.get("unit", ""),
                        record.get("analysis_status", ""),
                        int(record.get("analysis_level", 0)),
                        int(record.get("needs_attention", 0)),
                        record.get("raw_text", ""),
                    ),
                )
                conn.commit()
                return cursor.lastrowid
            finally:
                conn.close()

    def query(
        self,
        metric_type: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        needs_attention: Optional[bool] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict]:
        conditions = []
        params: List[Any] = []

        if metric_type:
            conditions.append("metric_type = ?")
            params.append(metric_type)
        if date_from:
            conditions.append("timestamp >= ?")
            params.append(date_from)
        if date_to:
            conditions.append("timestamp <= ?")
            params.append(date_to)
        if needs_attention is not None:
            conditions.append("needs_attention = ?")
            params.append(int(needs_attention))

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

        conn = self._get_conn()
        try:
            rows = conn.execute(
                f"SELECT * FROM vital_records {where} ORDER BY timestamp DESC LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_summary(self, days: int = 30) -> Dict[str, Any]:
        cutoff = (datetime.now() - timedelta(days=days)).isoformat()
        conn = self._get_conn()
        try:
            total = conn.execute(
                "SELECT COUNT(*) as cnt FROM vital_records WHERE timestamp >= ?", (cutoff,)
            ).fetchone()["cnt"]

            by_type = conn.execute(
                """SELECT metric_type, COUNT(*) as cnt, MAX(timestamp) as latest
                   FROM vital_records WHERE timestamp >= ?
                   GROUP BY metric_type ORDER BY cnt DESC""",
                (cutoff,),
            ).fetchall()

            attention_count = conn.execute(
                "SELECT COUNT(*) as cnt FROM vital_records WHERE timestamp >= ? AND needs_attention = 1",
                (cutoff,),
            ).fetchone()["cnt"]

            return {
                "days": days,
                "total_records": total,
                "attention_count": attention_count,
                "by_type": [dict(r) for r in by_type],
            }
        finally:
            conn.close()

    def get_latest(self, metric_type: str) -> Optional[Dict]:
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM vital_records WHERE metric_type = ? ORDER BY timestamp DESC LIMIT 1",
                (metric_type,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()
