"""L2 deep-idle power policy for edge Med-Agent (Jetson Orin).

Deep idle (after prolonged SessionPhase=idle):
  • Stop llama-server to free unified memory / GPU
  • Slow background monitors
  • Cloud-first routing overlay (when enabled)
  • Disable RAG graph in QoS overlay

Wake on user activity (ASR / Web): restore flags, lazy-start llama-server.
"""

from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
from urllib.request import urlopen
from typing import Any, Callable, Dict, Optional


class PowerMode:
    ACTIVE = "active"
    DEEP_IDLE = "deep_idle"


class LlamaServerManager:
    """Best-effort start/stop for external llama-server process."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9099,
        workspace_root: Optional[str] = None,
        logger=None,
    ):
        self.host = host
        self.port = int(port)
        self.workspace_root = workspace_root or os.environ.get("MED_AGENT_WS", "")
        self.logger = logger
        self._start_lock = threading.Lock()

    def is_running(self) -> bool:
        try:
            with socket.create_connection((self.host, self.port), timeout=1.0):
                return True
        except OSError:
            return False

    def stop(self) -> bool:
        if not self.is_running() and not self._pid_hint():
            return True
        scripts = []
        if self.workspace_root:
            scripts.append(os.path.join(self.workspace_root, "scripts", "stop_llama_server.sh"))
        for script in scripts:
            if os.path.isfile(script):
                try:
                    env = {**os.environ, "PORT": str(self.port), "HOST": self.host}
                    subprocess.run(
                        ["bash", script],
                        env=env,
                        timeout=12,
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except Exception as e:
                    if self.logger:
                        self.logger.warn(f"stop_llama script failed: {e}")
        try:
            subprocess.run(
                ["pkill", "-f", f"llama-server.*--port[ =]{self.port}"],
                timeout=5,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
        time.sleep(0.25)
        running = self.is_running()
        if self.logger:
            self.logger.info(f"LlamaServer stop → running={running}")
        return not running

    def _pid_hint(self) -> bool:
        try:
            out = subprocess.check_output(
                ["pgrep", "-f", f"llama-server.*--port[ =]{self.port}"],
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            return bool(out.strip())
        except Exception:
            return False

    def start_async(self) -> bool:
        with self._start_lock:
            if self.is_running():
                return True
            script = ""
            if self.workspace_root:
                script = os.path.join(self.workspace_root, "scripts", "start_llama_server.sh")
            if not script or not os.path.isfile(script):
                if self.logger:
                    self.logger.warn("start_llama_server.sh not found — skip lazy start")
                return False
            try:
                env = {**os.environ, "PORT": str(self.port), "HOST": self.host}
                subprocess.Popen(
                    ["bash", script],
                    cwd=self.workspace_root,
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                if self.logger:
                    self.logger.info("LlamaServer lazy-start dispatched")
                return True
            except Exception as e:
                if self.logger:
                    self.logger.warn(f"LlamaServer start failed: {e}")
                return False

    def wait_until_ready(self, timeout_sec: float = 40.0) -> bool:
        """Wait for a newly started llama-server to finish loading its model."""
        deadline = time.monotonic() + max(0.0, timeout_sec)
        url = f"http://{self.host}:{self.port}/health"
        while True:
            try:
                with urlopen(url, timeout=1.0) as response:
                    if response.status == 200:
                        return True
            except Exception:
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))


class PowerPolicy:
    """L2 deep-idle supervisor (application-level, not OS suspend)."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        deep_idle_sec: float = 600.0,
        stop_llama: bool = True,
        cloud_first: bool = True,
        slow_poll: bool = True,
        llama: Optional[LlamaServerManager] = None,
        logger=None,
        on_enter_deep_idle: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_wake: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.enabled = bool(enabled)
        self.deep_idle_sec = float(deep_idle_sec)
        self.stop_llama = bool(stop_llama)
        self.cloud_first = bool(cloud_first)
        self.slow_poll = bool(slow_poll)
        self.llama = llama or LlamaServerManager(logger=logger)
        self.logger = logger
        self.on_enter_deep_idle = on_enter_deep_idle
        self.on_wake = on_wake
        self._mode = PowerMode.ACTIVE
        self._last_activity = time.time()
        self._entered_at: Optional[float] = None
        self._saved: Dict[str, Any] = {}
        self._lock = threading.Lock()

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    def touch(self, reason: str = "activity"):
        with self._lock:
            wake = None
            if self._mode == PowerMode.DEEP_IDLE:
                wake = self._wake_nolock(reason=reason)
            self._last_activity = time.time()
            return wake

    def tick(self, session_phase: str, busy: bool) -> Optional[Dict[str, Any]]:
        if not self.enabled:
            return None
        with self._lock:
            if busy or session_phase != "idle":
                self._last_activity = time.time()
                if self._mode == PowerMode.DEEP_IDLE:
                    return self._wake_nolock(reason="busy")
                return None
            if self._mode == PowerMode.DEEP_IDLE:
                return None
            idle_for = time.time() - self._last_activity
            if idle_for < self.deep_idle_sec:
                return None
            return self._enter_deep_idle_nolock(idle_for=idle_for)

    def qos_overlay(self) -> Dict[str, Any]:
        with self._lock:
            if self._mode != PowerMode.DEEP_IDLE:
                return {"power_mode": PowerMode.ACTIVE}
            overlay = {
                "power_mode": PowerMode.DEEP_IDLE,
                "graph_enabled": False,
                "rag_top_k": 0,
                "graph_multi_hop": False,
                "streaming_mode": False,
                "force_local_runtime": False,
                "cloud_eligible": True,
                "prefer_offline": False,
            }
            if self.cloud_first:
                overlay["model_tier"] = "cloud"
            return overlay

    def public_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "power_mode": self._mode,
                "deep_idle_sec": self.deep_idle_sec,
                "idle_for_sec": round(max(0.0, time.time() - self._last_activity), 1),
                "deep_idle_since": self._entered_at,
                "llama_running": self.llama.is_running() if self.llama else None,
                "l2_enabled": self.enabled,
            }

    def _enter_deep_idle_nolock(self, idle_for: float) -> Dict[str, Any]:
        self._mode = PowerMode.DEEP_IDLE
        self._entered_at = time.time()
        info = {
            "event": "enter_deep_idle",
            "idle_for_sec": round(idle_for, 1),
            "llama_stopped": False,
        }
        if self.stop_llama and self.llama:
            info["llama_stopped"] = self.llama.stop()
        if self.logger:
            self.logger.info(
                f"Power L2 deep_idle after {idle_for:.0f}s "
                f"(llama_stopped={info['llama_stopped']})"
            )
        if self.on_enter_deep_idle:
            try:
                self.on_enter_deep_idle(info)
            except Exception as e:
                if self.logger:
                    self.logger.warn(f"on_enter_deep_idle: {e}")
        return info

    def _wake_nolock(self, reason: str = "activity") -> Dict[str, Any]:
        was_deep = self._mode == PowerMode.DEEP_IDLE
        self._mode = PowerMode.ACTIVE
        self._entered_at = None
        self._last_activity = time.time()
        info = {
            "event": "wake",
            "reason": reason,
            "was_deep_idle": was_deep,
            "llama_starting": False,
        }
        if was_deep and self.stop_llama and self.llama:
            info["llama_starting"] = self.llama.start_async()
        if was_deep and self.logger:
            self.logger.info(f"Power wake ({reason}) llama_starting={info['llama_starting']}")
        if was_deep and self.on_wake:
            try:
                self.on_wake(info)
            except Exception as e:
                if self.logger:
                    self.logger.warn(f"on_wake: {e}")
        return info
