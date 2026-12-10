"""Local, one-shot approval gate for side-effecting Agent actions."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import uuid
from typing import Callable, Dict, Optional


class HumanApprovalGate:
    @staticmethod
    def sign_web_decision(secret: bytes, request_id: str, approved: bool) -> str:
        message = f"{request_id}:{int(approved)}".encode("utf-8")
        return hmac.new(secret, message, hashlib.sha256).hexdigest()

    @staticmethod
    def verify_web_decision(secret: bytes, request_id: str,
                            approved: bool, signature: str) -> bool:
        if not isinstance(signature, str):
            return False
        expected = HumanApprovalGate.sign_web_decision(secret, request_id, approved)
        return hmac.compare_digest(expected, signature)

    def __init__(self, audit_path: str, ttl_seconds: float = 45.0):
        self.audit_path = audit_path
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._pending: Optional[Dict] = None

    @staticmethod
    def voice_decision(text: str) -> Optional[bool]:
        clean = "".join((text or "").split()).strip("。！!，,")
        if clean == "确认设置":
            return True
        if clean in ("取消设置", "不设置"):
            return False
        return None

    def _audit(self, event: str, request: Dict, channel: str = "") -> None:
        payload = json.dumps(request["payload"], ensure_ascii=False, sort_keys=True)
        record = {
            "ts": time.time(), "event": event, "request_id": request["request_id"],
            "action": request["action"], "channel": channel,
            "payload_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        }
        os.makedirs(os.path.dirname(os.path.abspath(self.audit_path)), exist_ok=True)
        with open(self.audit_path, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def _public(request: Dict) -> Dict:
        return {key: value for key, value in request.items() if key != "deadline"}

    def create(self, action: str, payload: Dict, channels) -> Dict:
        if action != "schedule_reminder":
            raise ValueError("unsupported approval action")
        if not channels or not set(channels) <= {"voice", "web"}:
            raise ValueError("invalid approval channels")
        payload = dict(payload)
        # Medication reminders always require a deliberate web control action.
        if payload.get("medication"):
            channels = ("web",)
        with self._lock:
            if self._pending:
                self._audit("superseded", self._pending)
            request = {
                "request_id": uuid.uuid4().hex,
                "action": action,
                "payload": dict(payload),
                "channels": sorted(set(channels)),
                "created_at": time.time(),
                "expires_at": time.time() + self.ttl_seconds,
                "deadline": time.monotonic() + self.ttl_seconds,
            }
            self._audit("requested", request)
            self._pending = request
            return self._public(request)

    def pending(self) -> Optional[Dict]:
        with self._lock:
            if not self._pending or time.monotonic() >= self._pending["deadline"]:
                return None
            return self._public(self._pending)

    def expire(self) -> Optional[Dict]:
        with self._lock:
            if not self._pending or time.monotonic() < self._pending["deadline"]:
                return None
            request = self._pending
            self._audit("expired", request)
            self._pending = None
            return self._public(request)

    def resolve(self, request_id: str, approved: bool, channel: str,
                execute: Callable[[Dict], None]) -> Dict:
        with self._lock:
            request = self._pending
            if not request or request["request_id"] != request_id:
                return {"request_id": request_id, "status": "stale"}
            if approved and request["payload"].get("medication") and channel != "web":
                return {"request_id": request_id, "status": "channel_not_allowed"}
            if time.monotonic() >= request["deadline"]:
                self._audit("expired", request)
                self._pending = None
                return {"request_id": request_id, "status": "expired"}
            if channel not in request["channels"]:
                return {"request_id": request_id, "status": "channel_not_allowed"}
            self._audit("approved" if approved else "rejected", request, channel)
            self._pending = None
            result = {"request_id": request_id, "action": request["action"],
                      "payload": dict(request["payload"]),
                      "status": "rejected"}
            if approved:
                try:
                    execute(request["payload"])
                except Exception as exc:
                    result["status"] = "execution_failed"
                    result["error"] = type(exc).__name__
                else:
                    result["status"] = "executed"
                try:
                    self._audit(result["status"], request, channel)
                except OSError:
                    # The action has already completed or failed; never replay it.
                    result["audit_failed"] = True
            return result
