"""Device registry — lightweight multi-endpoint adapter for the edge platform.

Any terminal (phone Web / HDMI kiosk / tablet) registers with:
  device_id, device_type, scene, capabilities[], meta

Capabilities (examples):
  display | chat_input | capture | tts_play | control
"""

from __future__ import annotations

import threading
import time
import uuid
import secrets
from datetime import datetime
from typing import Any, Dict, List, Optional, Set


DEFAULT_CAPS = {
    "web": ["display", "chat_input", "capture", "control"],
    "kiosk": ["display"],
    "tablet": ["display", "chat_input", "capture", "control"],
    "speaker": ["tts_play"],
}


class DeviceRegistry:
    """In-process device table with heartbeat TTL."""

    DEFAULT_TTL_SEC = 45.0

    def __init__(self, ttl_sec: float = None, logger=None):
        self.ttl = float(ttl_sec if ttl_sec is not None else self.DEFAULT_TTL_SEC)
        self.logger = logger
        self._lock = threading.Lock()
        self._devices: Dict[str, Dict[str, Any]] = {}
        self._tokens: Dict[str, str] = {}

    def register(
        self,
        device_id: Optional[str] = None,
        device_type: str = "web",
        scene: str = "home",
        capabilities: Optional[List[str]] = None,
        meta: Optional[Dict[str, Any]] = None,
        sid: Optional[str] = None,
        token: Optional[str] = None,
    ) -> Dict[str, Any]:
        did = device_id or f"dev-{uuid.uuid4().hex[:10]}"
        caps = list(capabilities) if capabilities else list(
            DEFAULT_CAPS.get(device_type, ["display"]))
        now = time.time()
        with self._lock:
            self._prune_locked()
            if did in self._devices and not self._valid_token_locked(did, token):
                raise ValueError("device_id_already_registered")
            binding_token = self._tokens.get(did) or secrets.token_urlsafe(32)
            rec = {
                "device_id": did,
                "device_type": device_type or "web",
                "scene": scene or "home",
                "capabilities": sorted(set(caps)),
                "meta": dict(meta or {}),
                "sid": sid,
                "registered_at": datetime.now().isoformat(timespec="seconds"),
                "last_seen": now,
                "expires_at": now + self.ttl,
                "online": True,
            }
            self._devices[did] = rec
            self._tokens[did] = binding_token
        if self.logger:
            self.logger.info(
                f"Device registered {did} type={device_type} scene={scene} caps={caps}")
        return {**rec, "binding_token": binding_token}

    def _valid_token_locked(self, device_id: str, token: Optional[str]) -> bool:
        expected = self._tokens.get(device_id)
        return bool(expected and token and secrets.compare_digest(expected, token))

    def heartbeat(self, device_id: str, sid: Optional[str] = None,
                  token: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            rec = self._devices.get(device_id)
            if not rec:
                return {"ok": False, "reason": "unknown_device"}
            if not self._valid_token_locked(device_id, token):
                return {"ok": False, "reason": "invalid_device_token"}
            rec["last_seen"] = time.time()
            rec["expires_at"] = time.time() + self.ttl
            rec["online"] = True
            if sid:
                rec["sid"] = sid
            return {"ok": True, "device_id": device_id, "ttl_sec": self.ttl}

    def unregister(self, device_id: str, sid: Optional[str] = None) -> bool:
        with self._lock:
            rec = self._devices.get(device_id)
            if not rec or (sid is not None and rec.get("sid") != sid):
                return False
            self._devices.pop(device_id)
            self._tokens.pop(device_id, None)
            return True

    def bind_sid(self, device_id: str, sid: str,
                 token: Optional[str] = None) -> bool:
        with self._lock:
            rec = self._devices.get(device_id)
            if not rec or not self._valid_token_locked(device_id, token):
                return False
            rec["sid"] = sid
            return True

    def unbind_sid(self, sid: str) -> Optional[str]:
        with self._lock:
            for did, rec in list(self._devices.items()):
                if rec.get("sid") == sid:
                    self._devices.pop(did, None)
                    self._tokens.pop(did, None)
                    return did
        return None

    def _prune_locked(self):
        now = time.time()
        dead = [d for d, r in self._devices.items() if float(r.get("expires_at", 0)) <= now]
        for d in dead:
            self._devices.pop(d, None)
            self._tokens.pop(d, None)

    def get(self, device_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            self._prune_locked()
            rec = self._devices.get(device_id)
            return dict(rec) if rec else None

    def list_devices(self, online_only: bool = True) -> List[Dict[str, Any]]:
        with self._lock:
            self._prune_locked()
            now = time.time()
            out = []
            for rec in self._devices.values():
                alive = float(rec.get("expires_at", 0)) > now
                if online_only and not alive:
                    continue
                item = dict(rec)
                item["online"] = alive
                item["remain_sec"] = round(max(0.0, float(rec["expires_at"]) - now), 1)
                out.append(item)
            return out

    def devices_with(self, capability: str, scene: Optional[str] = None) -> List[Dict[str, Any]]:
        caps_need = capability
        out = []
        for rec in self.list_devices(online_only=True):
            if caps_need not in (rec.get("capabilities") or []):
                continue
            if scene and rec.get("scene") != scene:
                continue
            out.append(rec)
        return out

    def summary(self) -> Dict[str, Any]:
        devices = self.list_devices(online_only=True)
        by_type: Dict[str, int] = {}
        by_scene: Dict[str, int] = {}
        for d in devices:
            by_type[d["device_type"]] = by_type.get(d["device_type"], 0) + 1
            by_scene[d["scene"]] = by_scene.get(d["scene"], 0) + 1
        return {
            "count": len(devices),
            "by_type": by_type,
            "by_scene": by_scene,
            "devices": devices,
        }
