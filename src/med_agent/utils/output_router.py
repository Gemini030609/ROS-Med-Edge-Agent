"""Output router — fan-out structured UI events to registered devices.

Agent produces one result; router builds a card and pushes to devices that
have the needed capability (and optionally match scene).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from utils.device_registry import DeviceRegistry
from utils.scene_profile import SceneProfileStore


EmitFn = Callable[[str, Dict[str, Any], Optional[List[str]]], None]
# emit(event_name, payload, target_sids|None)  None = broadcast


class OutputRouter:
    """Build ui_push cards and deliver via Socket.IO (or any emit callback)."""

    def __init__(
        self,
        devices: DeviceRegistry,
        scenes: SceneProfileStore,
        emit_fn: Optional[EmitFn] = None,
        logger=None,
    ):
        self.devices = devices
        self.scenes = scenes
        self.emit_fn = emit_fn
        self.logger = logger
        self.last_card: Optional[Dict[str, Any]] = None

    def set_emit(self, emit_fn: EmitFn):
        self.emit_fn = emit_fn

    def make_card(
        self,
        *,
        title: str = "",
        body: str = "",
        kind: str = "assistant",
        risk: Optional[str] = None,
        actions: Optional[List[Dict]] = None,
        extra: Optional[Dict] = None,
    ) -> Dict[str, Any]:
        card = {
            "type": "ui_card",
            "kind": kind,
            "title": title or ("助手回复" if kind == "assistant" else ""),
            "body": body or "",
            "risk": risk,
            "actions": actions or [],
            "ts": datetime.now().isoformat(timespec="seconds"),
            **(extra or {}),
        }
        self.last_card = card
        return card

    def _targets(self, capability: str = "display", scene: Optional[str] = None) -> List[Dict]:
        return self.devices.devices_with(capability, scene=scene)

    def push(
        self,
        card: Dict[str, Any],
        *,
        capability: str = "display",
        scene: Optional[str] = None,
        device_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Push card to matching devices. Returns delivery summary."""
        if device_id:
            rec = self.devices.get(device_id)
            targets = [rec] if rec and capability in (rec.get("capabilities") or []) else []
        else:
            targets = self._targets(capability, scene=scene)

        sids = list(dict.fromkeys(t.get("sid") for t in targets if t.get("sid")))
        delivered = 0
        if self.emit_fn and sids:
            try:
                self.emit_fn("ui_push", card, sids)
                delivered = len(sids)
            except Exception as e:
                if self.logger:
                    self.logger.warn(f"OutputRouter emit failed: {e}")

        return {
            "ok": True,
            "delivered": delivered,
            "targets": [t.get("device_id") for t in targets if t.get("sid")],
            "card_kind": card.get("kind"),
        }

    def push_text(self, text: str, kind: str = "assistant", **extra) -> Dict[str, Any]:
        short = (text or "").strip().replace("\n", " ")
        if len(short) > 48:
            short = short[:48] + "…"
        title = short if kind == "assistant" else ("您说" if kind == "user" else "")
        card = self.make_card(title=title, body=text or "", kind=kind, extra=extra)
        return self.push(card)

    def push_status(self, status: Dict[str, Any]) -> Dict[str, Any]:
        card = {
            "type": "ui_status",
            "kind": "status",
            "status": status,
            "ts": datetime.now().isoformat(timespec="seconds"),
        }
        return self.push(card, capability="display")

    def push_route(self, route: Dict[str, Any]) -> Dict[str, Any]:
        card = {
            "type": "ui_route",
            "kind": "route",
            "route": route,
            "title": f"路由 → {(route or {}).get('target', '—')}",
            "body": (route or {}).get("reason") or "",
            "ts": datetime.now().isoformat(timespec="seconds"),
        }
        return self.push(card, capability="display")
