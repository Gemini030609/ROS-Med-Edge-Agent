"""Skin record storage — SQLite for metadata + Milvus for semantic retrieval."""

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Dict, List, Optional


CREATE_SKIN_TABLE = """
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
);
"""

CREATE_SKIN_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_skin_body_time ON skin_records(body_part, timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_skin_risk ON skin_records(risk_level, timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_skin_created ON skin_records(created_at);",
]


class SkinRecordStore:
    """Store and retrieve skin observation records."""

    def __init__(self, db_path: str, knowledge_base=None, logger=None):
        self.db_path = db_path
        self.knowledge_base = knowledge_base
        self.logger = logger
        self._lock = threading.Lock()

        os.makedirs(os.path.dirname(db_path) if os.path.dirname(db_path) else ".", exist_ok=True)
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._lock:
            conn = self._get_conn()
            try:
                conn.execute(CREATE_SKIN_TABLE)
                for idx_sql in CREATE_SKIN_INDEXES:
                    conn.execute(idx_sql)
                conn.commit()
            finally:
                conn.close()

    # ---- public API ----

    def store(self, record: Dict) -> int:
        """Store a skin observation record. Returns row id."""
        embedding_text = self._build_embedding_text(record)

        with self._lock:
            conn = self._get_conn()
            try:
                cursor = conn.execute(
                    "INSERT INTO skin_records "
                    "(timestamp, body_part, image_path, description, "
                    "color_desc, size_desc, shape_desc, risk_flags, risk_level, embedding_text) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        record.get("timestamp", datetime.now().isoformat()),
                        record.get("body_part", "未知"),
                        record.get("image_path", ""),
                        record.get("description", ""),
                        record.get("color_desc", ""),
                        record.get("size_desc", ""),
                        record.get("shape_desc", ""),
                        json.dumps(record.get("risk_flags", []), ensure_ascii=False),
                        record.get("risk_level", "low"),
                        embedding_text,
                    ),
                )
                conn.commit()
                row_id = cursor.lastrowid
            finally:
                conn.close()

        if self.knowledge_base and embedding_text:
            self._index_embedding(row_id, embedding_text)

        if self.logger:
            self.logger.info(f"Skin record stored: id={row_id}, part={record.get('body_part')}")
        return row_id

    def search(self, body_part: str = None, days: int = 90, limit: int = 5) -> List[Dict]:
        """Search records by body part and time range.

        Args:
            body_part: Filter by body part (None = all parts)
            days: Lookback window in days
            limit: Max records to return
        """
        date_from = (datetime.now() - timedelta(days=days)).isoformat()

        with self._lock:
            conn = self._get_conn()
            try:
                if body_part:
                    rows = conn.execute(
                        "SELECT * FROM skin_records "
                        "WHERE body_part = ? AND timestamp >= ? "
                        "ORDER BY timestamp DESC LIMIT ?",
                        (body_part, date_from, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM skin_records "
                        "WHERE timestamp >= ? "
                        "ORDER BY timestamp DESC LIMIT ?",
                        (date_from, limit),
                    ).fetchall()
            finally:
                conn.close()

        results = []
        for r in rows:
            d = dict(r)
            try:
                d["risk_flags"] = json.loads(d.get("risk_flags", "[]"))
            except (json.JSONDecodeError, TypeError):
                d["risk_flags"] = []
            results.append(d)
        return results

    def get_latest(self, body_part: str) -> Optional[Dict]:
        """Get the most recent record for a body part."""
        records = self.search(body_part=body_part, days=365, limit=1)
        return records[0] if records else None

    def get_summary(self, days: int = 90) -> Dict:
        """Get summary statistics for all tracked body parts."""
        date_from = (datetime.now() - timedelta(days=days)).isoformat()

        with self._lock:
            conn = self._get_conn()
            try:
                total = conn.execute(
                    "SELECT COUNT(*) as cnt FROM skin_records WHERE timestamp >= ?",
                    (date_from,),
                ).fetchone()["cnt"]

                by_part = conn.execute(
                    "SELECT body_part, COUNT(*) as cnt, MAX(timestamp) as latest "
                    "FROM skin_records WHERE timestamp >= ? "
                    "GROUP BY body_part ORDER BY cnt DESC",
                    (date_from,),
                ).fetchall()

                high_risk = conn.execute(
                    "SELECT COUNT(*) as cnt FROM skin_records "
                    "WHERE risk_level = 'high' AND timestamp >= ?",
                    (date_from,),
                ).fetchone()["cnt"]
            finally:
                conn.close()

        return {
            "days": days,
            "total_records": total,
            "high_risk_count": high_risk,
            "by_body_part": [{"part": r["body_part"], "count": r["cnt"],
                              "latest": r["latest"]} for r in by_part],
        }

    def cleanup_images(self, days: int = 30):
        """Remove image files older than N days (keep DB records)."""
        cutoff = (datetime.now() - timedelta(days=days)).isoformat()

        with self._lock:
            conn = self._get_conn()
            try:
                rows = conn.execute(
                    "SELECT id, image_path FROM skin_records "
                    "WHERE created_at < ? AND image_path != ''",
                    (cutoff,),
                ).fetchall()

                cleaned = 0
                for r in rows:
                    path = r["image_path"]
                    if os.path.exists(path):
                        try:
                            os.remove(path)
                            conn.execute(
                                "UPDATE skin_records SET image_path = '' WHERE id = ?",
                                (r["id"],),
                            )
                            cleaned += 1
                        except OSError:
                            pass
                conn.commit()
            finally:
                conn.close()

        if self.logger:
            self.logger.info(f"Cleaned {cleaned} old skin images (>{days} days)")
        return cleaned

    # ---- internal ----

    def _build_embedding_text(self, record: Dict) -> str:
        parts = [
            f"部位: {record.get('body_part', '')}",
            f"描述: {record.get('description', '')}",
            f"颜色特征: {record.get('color_desc', '')}",
            f"大小特征: {record.get('size_desc', '')}",
            f"形状特征: {record.get('shape_desc', '')}",
            f"风险等级: {record.get('risk_level', '')}",
        ]
        return "\n".join(parts)

    def _index_embedding(self, row_id: int, text: str):
        """Index the record in the RAG knowledge base for semantic search."""
        try:
            self.knowledge_base.build()
        except Exception:
            pass
