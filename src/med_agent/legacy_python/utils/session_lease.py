"""Web / HMI control-session lease (inexus-style exclusive control, lightweight).

Only one browser client may send commands (text / capture) at a time.
Read-only status remains available to everyone.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, Optional


class ControlSession:
    """Exclusive write-control lease for the Web UI."""

    DEFAULT_TTL_SEC = 30.0

    def __init__(self, ttl_sec: float = None, logger=None):
        self.ttl = float(ttl_sec if ttl_sec is not None else self.DEFAULT_TTL_SEC)
        self.logger = logger
        self._lock = threading.Lock()
        self._holder: Optional[str] = None
        self._expires_at: float = 0.0
        self._acquired_at: Optional[str] = None
        self._meta: Dict[str, Any] = {}

    def _alive(self) -> bool:
        return bool(self._holder) and self._expires_at > time.time()

    def status(self, client_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            alive = self._alive()
            remain = max(0.0, self._expires_at - time.time()) if alive else 0.0
            return {
                "holder": self._holder if alive else None,
                "alive": alive,
                "ttl_sec": self.ttl,
                "remain_sec": round(remain, 1),
                "is_mine": bool(client_id and alive and client_id == self._holder),
                "acquired_at": self._acquired_at if alive else None,
                "meta": dict(self._meta) if alive else {},
            }

    def acquire(self, client_id: Optional[str] = None, meta: Optional[Dict] = None) -> Dict[str, Any]:
        cid = client_id or f"web-{uuid.uuid4().hex[:10]}"
        with self._lock:
            now = time.time()
            if self._holder and self._expires_at > now and self._holder != cid:
                return {
                    "ok": False,
                    "client_id": cid,
                    "reason": "busy",
                    "holder": self._holder,
                    "remain_sec": round(self._expires_at - now, 1),
                }
            self._holder = cid
            self._expires_at = now + self.ttl
            self._acquired_at = datetime.now().isoformat()
            self._meta = dict(meta or {})
            if self.logger:
                self.logger.info(f"ControlSession acquired by {cid}")
            return {
                "ok": True,
                "client_id": cid,
                "ttl_sec": self.ttl,
                "remain_sec": self.ttl,
                "holder": cid,
            }

    def renew(self, client_id: str) -> Dict[str, Any]:
        with self._lock:
            if not client_id or self._holder != client_id or not self._alive():
                return {"ok": False, "reason": "not_holder_or_expired"}
            self._expires_at = time.time() + self.ttl
            return {
                "ok": True,
                "client_id": client_id,
                "remain_sec": self.ttl,
                "holder": client_id,
            }

    def release(self, client_id: str) -> Dict[str, Any]:
        with self._lock:
            if self._holder and self._holder != client_id:
                return {"ok": False, "reason": "not_holder"}
            was = self._holder
            self._holder = None
            self._expires_at = 0.0
            self._acquired_at = None
            self._meta = {}
            if self.logger and was:
                self.logger.info(f"ControlSession released by {client_id}")
            return {"ok": True, "released": was}

    def has_control(self, client_id: str) -> bool:
        with self._lock:
            return bool(client_id) and self._alive() and self._holder == client_id

    def force_release(self):
        with self._lock:
            self._holder = None
            self._expires_at = 0.0
            self._acquired_at = None
            self._meta = {}
