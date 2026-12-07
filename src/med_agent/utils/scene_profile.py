"""Scene profiles — same cerebrum/cerebellum, different device shells."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "home": {
        "label": "家庭",
        "layout": "chat",
        "allow_input": True,
        "allow_capture": True,
        "allow_control": True,
        "anonymous": False,
        "show_chat": True,
        "show_route": True,
        "show_telemetry": True,
        "card_style": "bubble",
        "volume": 0.7,
        "language": "zh",
        "theme": "dark",
    },
    "clinic_kiosk": {
        "label": "诊室/候诊大屏",
        "layout": "kiosk",
        "allow_input": False,
        "allow_capture": False,
        "allow_control": False,
        "anonymous": True,
        "show_chat": False,
        "show_route": True,
        "show_telemetry": False,
        "card_style": "hero",
        "volume": 0.9,
        "language": "zh",
        "theme": "kiosk",
    },
    "ward_screen": {
        "label": "病房屏幕",
        "layout": "kiosk",
        "allow_input": False,
        "allow_capture": False,
        "allow_control": False,
        "anonymous": True,
        "show_chat": False,
        "show_route": False,
        "show_telemetry": False,
        "card_style": "hero",
        "volume": 0.5,
        "language": "zh",
        "theme": "ward",
    },
    "nurse_station": {
        "label": "护士站",
        "layout": "chat",
        "allow_input": True,
        "allow_capture": True,
        "allow_control": True,
        "anonymous": False,
        "show_chat": True,
        "show_route": True,
        "show_telemetry": True,
        "card_style": "bubble",
        "volume": 0.4,
        "language": "zh",
        "theme": "dark",
    },
}


def _deep_merge(base: Dict, override: Dict) -> Dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class SceneProfileStore:
    """Load scene profiles from YAML with safe defaults."""

    def __init__(self, path: Optional[str] = None, logger=None):
        self.logger = logger
        self._profiles: Dict[str, Dict[str, Any]] = {
            k: dict(v) for k, v in _DEFAULTS.items()
        }
        self.default_scene = "home"
        if path:
            self.load(path)

    def load(self, path: str) -> bool:
        if not path or not os.path.isfile(path):
            return False
        try:
            import yaml
            with open(path, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            self.default_scene = data.get("default_scene") or self.default_scene
            scenes = data.get("scenes") or {}
            for name, cfg in scenes.items():
                base = self._profiles.get(name) or dict(_DEFAULTS.get("home", {}))
                self._profiles[name] = _deep_merge(base, cfg or {})
            if self.logger:
                self.logger.info(
                    f"Scene profiles loaded: {list(self._profiles)} from {path}")
            return True
        except Exception as e:
            if self.logger:
                self.logger.warn(f"Scene profile load failed: {e}")
            return False

    def names(self) -> List[str]:
        return sorted(self._profiles.keys())

    def get(self, name: Optional[str] = None) -> Dict[str, Any]:
        key = name or self.default_scene
        if key not in self._profiles:
            key = self.default_scene if self.default_scene in self._profiles else "home"
        prof = dict(self._profiles.get(key) or _DEFAULTS["home"])
        prof["name"] = key
        return prof

    def list_public(self) -> List[Dict[str, Any]]:
        return [self.get(n) for n in self.names()]
