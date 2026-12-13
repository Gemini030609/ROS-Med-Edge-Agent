"""Edge-adaptive QoS for on-device medical Agent (Jetson Orin).

Combines network latency, CPU/RAM/thermal pressure (unified memory ≈ VRAM on
Orin) into a single decision table: model tier, streaming, RAG depth, graph
hops, history length, and TTS sample rate.

Designed for low-memory defaults: prefer offline tiny/small tiers and shrink
retrieval when the board is hot or memory-tight.
"""

from __future__ import annotations

import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None


class NetworkMonitor:
    def __init__(self, logger=None, check_interval: int = 10, timeout: int = 5,
                 probe_url: str = "https://api.deepseek.com"):
        self.logger = logger
        self.check_interval = check_interval
        self.timeout = timeout
        self._online = False
        self._latency = 9999.0
        self._lock = threading.Lock()
        self._check_thread = None
        self._running = False
        self._stop_event = threading.Event()
        self.set_probe_url(probe_url)

    def set_probe_url(self, url: str):
        parsed = urllib.parse.urlsplit(str(url or ""))
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("Network probe requires an HTTP(S) cloud endpoint")
        with self._lock:
            self.probe_url = str(url).rstrip("/")
            self._online = False
            self._latency = 9999.0

    def start(self):
        if self._running:
            return
        self._stop_event.clear()
        self._running = True
        self._check_thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self._check_thread.start()

    def stop(self):
        self._running = False
        self._stop_event.set()
        if self._check_thread:
            self._check_thread.join(timeout=1)

    def set_check_interval(self, interval_sec: float):
        self.check_interval = max(1.0, float(interval_sec))

    def _monitor_loop(self):
        while self._running:
            self._probe()
            self._stop_event.wait(self.check_interval)

    def _probe(self):
        start = time.perf_counter()
        online = False
        latency = 9999.0
        with self._lock:
            probe_url = self.probe_url
        try:
            request = urllib.request.Request(probe_url, method="HEAD")
            with urllib.request.urlopen(request, timeout=self.timeout):
                online = True
        except urllib.error.HTTPError as exc:
            # An API's 4xx response still proves that the host is reachable.
            online = exc.code < 500 and exc.code not in (407, 429)
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        if online:
            latency = (time.perf_counter() - start) * 1000.0
        with self._lock:
            self._online = online
            self._latency = latency

    def is_online(self) -> bool:
        with self._lock:
            return self._online

    def get_latency(self) -> float:
        with self._lock:
            return self._latency

    def get_network_quality(self) -> str:
        """Classify link for elastic medical Agent: excellent|good|weak|offline.

        Thresholds tuned for Jetson home Wi-Fi / 5G hotspot to cloud LLM APIs.
        """
        with self._lock:
            if not self._online:
                return "offline"
            lat = self._latency
        if lat < 150:
            return "excellent"
        if lat < 500:
            return "good"
        if lat < 1500:
            return "weak"
        return "offline"


class SystemResourceMonitor:
    """CPU / unified-memory / thermal monitor. On Jetson, RAM pressure ≈ VRAM."""

    def __init__(self, logger=None, check_interval: int = 3):
        self.logger = logger
        self.check_interval = check_interval
        self._cpu_percent = 0.0
        self._memory_percent = 0.0
        self._memory_available_mb = 0.0
        self._temperature = 0.0
        self._gpu_mem_used_mb = 0.0
        self._resource_level = "normal"
        self._lock = threading.Lock()
        self._check_thread = None
        self._running = False
        self._stop_event = threading.Event()

    def start(self):
        if self._running:
            return
        self._stop_event.clear()
        self._running = True
        self._check_thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self._check_thread.start()

    def stop(self):
        self._running = False
        self._stop_event.set()
        if self._check_thread:
            self._check_thread.join(timeout=1)

    def set_check_interval(self, interval_sec: float):
        self.check_interval = max(1.0, float(interval_sec))

    def _monitor_loop(self):
        while self._running:
            self._check_resources()
            self._stop_event.wait(self.check_interval)

    @staticmethod
    def _read_jetson_gpu_mem_mb() -> float:
        """Best-effort GPU/unified mem used (MB). Returns 0 if unavailable."""
        candidates = [
            "/sys/devices/gpu.0/load",
        ]
        # tegrastats is heavy; prefer /proc/meminfo already covered by psutil.
        # Optional: parse nvidia-smi if present (desktop), ignore on failure.
        try:
            import subprocess
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                stderr=subprocess.DEVNULL,
                timeout=1.5,
            )
            return float(out.decode().strip().split("\n")[0])
        except Exception:
            return 0.0

    @staticmethod
    def _read_linux_memory() -> tuple[float, float]:
        values = {}
        with open('/proc/meminfo', encoding='ascii') as info:
            for line in info:
                key, _, value = line.partition(':')
                if key in ('MemTotal', 'MemAvailable'):
                    values[key] = int(value.strip().split()[0])
        total = values['MemTotal']
        available = values['MemAvailable']
        return (100.0 * (total - available) / total, available / 1024.0)

    def _check_resources(self):
        try:
            if psutil is None:
                cpu_percent = 0.0
                memory_percent, memory_available_mb = self._read_linux_memory()
            else:
                cpu_percent = psutil.cpu_percent(interval=0.2)
                memory = psutil.virtual_memory()
                memory_percent = memory.percent
                memory_available_mb = memory.available / (1024 * 1024)
            temperature = 0.0
            if psutil is not None:
                try:
                    temps = psutil.sensors_temperatures()
                    if temps:
                        for _name, entries in temps.items():
                            for entry in entries:
                                if entry.current:
                                    temperature = max(temperature, entry.current)
                except Exception:
                    temperature = 0.0

            gpu_mem = self._read_jetson_gpu_mem_mb()

            # Orin unified memory: treat low available RAM as VRAM pressure.
            mem_floor = float(os.environ.get("MED_AGENT_MEM_FLOOR_MB", "800"))
            if memory_available_mb < mem_floor * 0.5 or memory_percent > 92 or temperature > 85:
                level = "critical"
            elif memory_available_mb < mem_floor or memory_percent > 82 or cpu_percent > 85 or temperature > 75:
                level = "high"
            elif memory_percent > 65 or cpu_percent > 55:
                level = "medium"
            else:
                level = "normal"

            with self._lock:
                self._cpu_percent = cpu_percent
                self._memory_percent = memory_percent
                self._memory_available_mb = memory_available_mb
                self._temperature = temperature
                self._gpu_mem_used_mb = gpu_mem
                self._resource_level = level
        except Exception as e:
            if self.logger:
                self.logger.error(f"Resource monitor error: {e}")

    def get_cpu_percent(self) -> float:
        with self._lock:
            return self._cpu_percent

    def get_memory_percent(self) -> float:
        with self._lock:
            return self._memory_percent

    def get_memory_available_mb(self) -> float:
        with self._lock:
            return self._memory_available_mb

    def get_temperature(self) -> float:
        with self._lock:
            return self._temperature

    def get_gpu_mem_used_mb(self) -> float:
        with self._lock:
            return self._gpu_mem_used_mb

    def get_resource_level(self) -> str:
        with self._lock:
            return self._resource_level


DEFAULT_EDGE_POLICY: Dict[str, Any] = {
    "prefer_offline": True,
    "default_model_tier": "local_small",
    "vram_safe": True,
    "offline_latency_ms": 1000,
    "levels": {
        "critical": {
            "model_tier": "local_tiny",
            "streaming_mode": False,
            "rag_top_k": 1,
            "graph_enabled": False,
            "graph_multi_hop": False,
            "tts_sample_rate": 16000,
            "max_history_turns": 2,
            "max_tokens": 256,
        },
        "high": {
            "model_tier": "local_tiny",
            "streaming_mode": False,
            "rag_top_k": 2,
            "graph_enabled": True,
            "graph_multi_hop": False,
            "tts_sample_rate": 16000,
            "max_history_turns": 4,
            "max_tokens": 384,
        },
        "medium": {
            "model_tier": "local_small",
            "streaming_mode": True,
            "rag_top_k": 2,
            "graph_enabled": True,
            "graph_multi_hop": False,
            "tts_sample_rate": 22050,
            "max_history_turns": 6,
            "max_tokens": 512,
        },
        "normal": {
            "model_tier": "local_small",
            "streaming_mode": True,
            "rag_top_k": 3,
            "graph_enabled": True,
            "graph_multi_hop": False,
            "tts_sample_rate": 22050,
            "max_history_turns": 8,
            "max_tokens": 512,
        },
    },
}


class EdgeAdaptiveController:
    """Produce a QoS decision from monitors + optional YAML policy overlay."""

    def __init__(
        self,
        network: NetworkMonitor,
        resources: SystemResourceMonitor,
        policy: Optional[Dict[str, Any]] = None,
        rag_top_k: int = 3,
        max_history_turns: int = 8,
        logger=None,
    ):
        self.network = network
        self.resources = resources
        self.policy = {**DEFAULT_EDGE_POLICY, **(policy or {})}
        if policy and "levels" in policy:
            merged_levels = {**DEFAULT_EDGE_POLICY["levels"]}
            for k, v in policy["levels"].items():
                merged_levels[k] = {**merged_levels.get(k, {}), **v}
            self.policy["levels"] = merged_levels
        self.rag_top_k = rag_top_k
        self.max_history_turns = max_history_turns
        self.logger = logger
        self._power_policy = None

    def set_power_policy(self, policy):
        """Optional L2 deep-idle overlay (utils.power_policy.PowerPolicy)."""
        self._power_policy = policy

    def decide(self) -> Dict[str, Any]:
        is_online = self.network.is_online()
        latency = self.network.get_latency()
        network_quality = (
            self.network.get_network_quality()
            if hasattr(self.network, "get_network_quality")
            else ("offline" if not is_online else "good")
        )
        resource_level = self.resources.get_resource_level()
        cpu_percent = self.resources.get_cpu_percent()
        memory_percent = self.resources.get_memory_percent()
        memory_available_mb = self.resources.get_memory_available_mb()
        temperature = self.resources.get_temperature()
        gpu_mem = self.resources.get_gpu_mem_used_mb()

        level_cfg = dict(self.policy["levels"].get(resource_level, self.policy["levels"]["medium"]))
        prefer_offline = bool(self.policy.get("prefer_offline", True))
        offline_latency = float(self.policy.get("offline_latency_ms", 1000))

        # Elastic load: weak/offline → full local runtime (availability first).
        elastic_force_local = network_quality in ("weak", "offline") or latency > offline_latency

        # Model tier for *local* llama-server / tiny; cloud target is decided by DynamicRouter.
        tier = level_cfg.get("model_tier", "local_small")
        if tier == "cloud":
            tier = self.policy.get("default_model_tier", "local_small")
        level_cfg["model_tier"] = tier

        if elastic_force_local or prefer_offline:
            if network_quality in ("weak", "offline"):
                level_cfg["streaming_mode"] = False
        else:
            level_cfg["streaming_mode"] = bool(level_cfg.get("streaming_mode", True)) and latency < 800

        # Extra VRAM clamp: never exceed configured rag/history ceilings.
        level_cfg["rag_top_k"] = min(int(level_cfg.get("rag_top_k", 2)), self.rag_top_k)
        level_cfg["max_history_turns"] = min(
            int(level_cfg.get("max_history_turns", 4)), self.max_history_turns
        )

        # If available memory is critically low, kill graph entirely.
        if memory_available_mb and memory_available_mb < 600:
            level_cfg["graph_enabled"] = False
            level_cfg["graph_multi_hop"] = False
            level_cfg["rag_top_k"] = 1
            level_cfg["model_tier"] = "local_tiny"
            level_cfg["streaming_mode"] = False

        decision = {
            "streaming_mode": bool(level_cfg.get("streaming_mode", False)),
            "model_tier": level_cfg.get("model_tier", "local_small"),
            "rag_top_k": int(level_cfg.get("rag_top_k", 2)),
            "graph_enabled": bool(level_cfg.get("graph_enabled", True)),
            "graph_multi_hop": bool(level_cfg.get("graph_multi_hop", False)),
            "tts_sample_rate": int(level_cfg.get("tts_sample_rate", 16000)),
            "max_history_turns": int(level_cfg.get("max_history_turns", 4)),
            "max_tokens": int(level_cfg.get("max_tokens", 512)),
            "network_status": "online" if is_online else "offline",
            "network_quality": network_quality,
            "force_local_runtime": elastic_force_local,
            "cloud_eligible": (not elastic_force_local) and network_quality in ("excellent", "good"),
            "latency_ms": round(latency, 2),
            "resource_level": resource_level,
            "cpu_percent": round(cpu_percent, 1),
            "memory_percent": round(memory_percent, 1),
            "memory_available_mb": round(memory_available_mb, 1),
            "gpu_mem_used_mb": round(gpu_mem, 1),
            "temperature": round(temperature, 1),
            "prefer_offline": prefer_offline,
        }

        if self.logger:
            self.logger.info(
                f"Edge QoS: tier={decision['model_tier']} stream={decision['streaming_mode']} "
                f"rag_k={decision['rag_top_k']} net_q={network_quality} "
                f"force_local={elastic_force_local} res={resource_level} "
                f"mem_free={decision['memory_available_mb']}MB"
            )
        if self._power_policy is not None:
            overlay = self._power_policy.qos_overlay() or {}
            if overlay.get("power_mode") == "deep_idle":
                for key, val in overlay.items():
                    if key == "power_mode":
                        decision[key] = val
                        continue
                    decision[key] = val
                if self.logger:
                    self.logger.info(f"Edge QoS power overlay: {overlay}")
        return decision
