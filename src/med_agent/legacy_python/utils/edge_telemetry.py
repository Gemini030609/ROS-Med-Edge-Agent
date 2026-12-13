"""Lightweight edge telemetry ring (inexus-scope inspired, not a servo oscilloscope)."""

from __future__ import annotations

import threading
from collections import deque
from datetime import datetime
from typing import Any, Deque, Dict, List, Optional


class EdgeTelemetry:
    """Fixed-size event ring for session / route / handoff / control."""

    def __init__(self, maxlen: int = 64):
        self._ring: Deque[Dict[str, Any]] = deque(maxlen=max(8, int(maxlen)))
        self._lock = threading.Lock()

    def emit(self, kind: str, **fields: Any) -> Dict[str, Any]:
        ev = {
            "t": datetime.now().isoformat(timespec="seconds"),
            "kind": kind,
            **{k: v for k, v in fields.items() if v is not None},
        }
        with self._lock:
            self._ring.append(ev)
        return ev

    def recent(self, n: int = 32) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._ring)
        if n <= 0:
            return items
        return items[-n:]

    def clear(self):
        with self._lock:
            self._ring.clear()


# Process-local shared ring (agent + web in same machine; each process has own).
_GLOBAL: Optional[EdgeTelemetry] = None
_GLOBAL_LOCK = threading.Lock()


def get_telemetry(maxlen: int = 64) -> EdgeTelemetry:
    global _GLOBAL
    with _GLOBAL_LOCK:
        if _GLOBAL is None:
            _GLOBAL = EdgeTelemetry(maxlen=maxlen)
        return _GLOBAL
