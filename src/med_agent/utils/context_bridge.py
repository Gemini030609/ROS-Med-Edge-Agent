"""Runtime context bridge — C++ KV cache + Python data providers.

Manages a singleton med_agent_cpp.RuntimeContext and periodically refreshes
cached data from SQLite/JSON sources (vital signs, user profile, medications,
task reminders). AgentCore reads from the cache instead of hitting slow storage
on every turn.

Usage:
    from utils.context_bridge import get_context, ContextBridge

    bridge = ContextBridge()
    bridge.set_vital_store(vital_store)
    bridge.set_long_memory(long_memory)
    bridge.start()  # background refresh thread

    # In agent_core.py:
    ctx = get_context()
    bp = ctx.get_ns("vital", "glucose")  # ~0.01ms (C++ memory)
"""

import json
import threading
import time

import med_agent_cpp


# Singleton instance
_global_bridge = None
_bridge_lock = threading.Lock()


def get_context() -> "med_agent_cpp.RuntimeContext":
    """Return the global RuntimeContext singleton, creating it if needed."""
    global _global_bridge
    with _bridge_lock:
        if _global_bridge is None:
            _global_bridge = ContextBridge()
            _global_bridge._ctx = med_agent_cpp.RuntimeContext(
                max_memory_mb=32
            )
        return _global_bridge._ctx


def get_bridge() -> "ContextBridge":
    """Return the global ContextBridge singleton, creating it if needed."""
    global _global_bridge
    with _bridge_lock:
        if _global_bridge is None:
            _global_bridge = ContextBridge()
            _global_bridge._ctx = med_agent_cpp.RuntimeContext(
                max_memory_mb=32
            )
        return _global_bridge


class ContextBridge:
    """Manages the C++ RuntimeContext and background data refresh."""

    # Default TTL values (seconds)
    TTL_VITAL = 60        # vital signs refresh every 60s
    TTL_PROFILE = 300     # user profile refresh every 5min
    TTL_MEDICATION = 120  # medication list refresh every 2min
    TTL_TASK = 120        # reminders refresh every 2min
    TTL_RAG_QUERY = 300   # RAG cache entries live 5min
    TTL_SESSION = 0       # session state never expires (lives until cleared)

    REFRESH_INTERVAL = 30  # background refresh every 30s

    def __init__(self, max_memory_mb: int = 32):
        self._ctx = med_agent_cpp.RuntimeContext(max_memory_mb=max_memory_mb)
        self._vital_store = None
        self._long_memory = None
        self._knowledge_base = None
        self._running = False
        self._refresh_thread = None

    @property
    def ctx(self) -> med_agent_cpp.RuntimeContext:
        return self._ctx

    def set_vital_store(self, store):
        """Attach the SQLite VitalStore for periodic refresh."""
        self._vital_store = store

    def set_long_memory(self, lm):
        """Attach LongTermMemoryManager for profile/medication refresh."""
        self._long_memory = lm

    def set_knowledge_base(self, kb):
        """Attach KnowledgeBase for RAG cache refresh."""
        self._knowledge_base = kb

    # ---- Session state (no TTL, manually cleared) ----

    def get_session(self, key: str, default: str = "") -> str:
        return self._ctx.get_or("session:" + key, default)

    def set_session(self, key: str, value: str):
        self._ctx.put("session:" + key, value, ttl_seconds=0)

    def set_session_json(self, key: str, data: dict):
        self._ctx.put("session:" + key, json.dumps(data, ensure_ascii=False),
                      ttl_seconds=0)

    def get_session_json(self, key: str) -> dict | None:
        v = self._ctx.get("session:" + key)
        if v is None:
            return None
        try:
            return json.loads(v)
        except Exception:
            return None

    def clear_session(self):
        self._ctx.clear_ns("session")

    # ---- Vital signs cache ----

    def get_vital(self, metric: str) -> str | None:
        """Get a single vital metric from cache (e.g., 'glucose', 'bp_sys')."""
        return self._ctx.get_ns("vital", metric)

    def get_all_vitals(self) -> dict:
        items = self._ctx.list_ns("vital")
        return {k: v for k, v in items}

    def _refresh_vitals(self):
        """Pull latest vital records from SQLite → cache in RuntimeContext."""
        if self._vital_store is None:
            return
        try:
            records = self._vital_store.query(limit=5)
            if not records:
                return
            # Cache metrics from the most recent record
            latest = records[0]
            for metric in ("glucose", "bp_sys", "bp_dia", "heart_rate",
                           "weight", "spo2", "temperature"):
                if metric in latest and latest[metric] is not None:
                    self._ctx.put_ns(
                        "vital", metric,
                        str(latest[metric]),
                        ttl_seconds=self.TTL_VITAL,
                    )
            # Store the full latest record as JSON
            self._ctx.put_ns(
                "vital", "latest_json",
                json.dumps(latest, ensure_ascii=False, default=str),
                ttl_seconds=self.TTL_VITAL,
            )
        except Exception:
            pass

    # ---- Profile cache ----

    def get_profile(self) -> dict | None:
        v = self._ctx.get_ns("profile", "data")
        if v is None:
            return None
        try:
            return json.loads(v)
        except Exception:
            return None

    def get_profile_field(self, field: str) -> str | None:
        return self._ctx.get_ns("profile", field)

    def _refresh_profile(self):
        if self._long_memory is None:
            return
        try:
            profile = self._long_memory._load_profile()
            if profile:
                self._ctx.put_ns(
                    "profile", "data",
                    json.dumps(profile, ensure_ascii=False),
                    ttl_seconds=self.TTL_PROFILE,
                )
                # Also cache individual fields for fast lookup
                for field in ("name", "age", "gender", "preferred_language",
                              "health_conditions", "allergies", "goals"):
                    val = profile.get(field)
                    if val is not None:
                        self._ctx.put_ns(
                            "profile", field,
                            str(val) if not isinstance(val, list)
                            else json.dumps(val, ensure_ascii=False),
                            ttl_seconds=self.TTL_PROFILE,
                        )
        except Exception:
            pass

    # ---- Medications cache ----

    def get_active_medications(self) -> list:
        v = self._ctx.get_ns("task", "active_medications")
        if v is None:
            return []
        try:
            return json.loads(v)
        except Exception:
            return []

    def _refresh_medications(self):
        if self._long_memory is None:
            return
        try:
            meds = []
            if hasattr(self._long_memory, "_load_medications_state"):
                med_state = self._long_memory._load_medications_state()
                if med_state and "active" in med_state:
                    meds = med_state["active"]
            # Fallback: try the profile's health section
            if not meds:
                profile = self._long_memory._load_profile()
                if profile:
                    meds = profile.get("medications", []) or []
            if meds:
                self._ctx.put_ns(
                    "task", "active_medications",
                    json.dumps(meds, ensure_ascii=False),
                    ttl_seconds=self.TTL_MEDICATION,
                )
        except Exception:
            pass

    # ---- Tasks / reminders cache ----

    def get_reminders(self) -> list:
        v = self._ctx.get_ns("task", "reminders")
        if v is None:
            return []
        try:
            return json.loads(v)
        except Exception:
            return []

    def _refresh_tasks(self):
        if self._long_memory is None:
            return
        try:
            tasks = self._long_memory.list_tasks(include_done=False, limit=10)
            self._ctx.put_ns(
                "task", "reminders",
                json.dumps(tasks, ensure_ascii=False, default=str),
                ttl_seconds=self.TTL_TASK,
            )
        except Exception:
            pass

    # ---- RAG cache ----

    def get_rag_cache(self, query_hash: str) -> str | None:
        """Get cached RAG context for a query (by hash key)."""
        return self._ctx.get_ns("rag", query_hash)

    def set_rag_cache(self, query_hash: str, context: str):
        self._ctx.put_ns("rag", query_hash, context, ttl_seconds=self.TTL_RAG_QUERY)

    # ---- Chat history cache ----

    def push_chat_message(self, role: str, content: str):
        """Append a message to the rolling chat history ring buffer."""
        idx_str = self._ctx.get_or("chat:index", "0")
        idx = int(idx_str)
        self._ctx.put_ns("chat", f"msg_{idx}",
                         json.dumps({"role": role, "content": content},
                                    ensure_ascii=False),
                         ttl_seconds=3600)
        self._ctx.put("chat:index", str(idx + 1))
        # Keep max 40 messages (20 turns), remove old ones
        if idx >= 40:
            self._ctx.remove("chat:msg_" + str(idx - 40))

    def get_chat_history(self) -> list:
        """Return recent chat messages as list of {role, content} dicts."""
        idx_str = self._ctx.get_or("chat:index", "0")
        idx = int(idx_str)
        start = max(0, idx - 20)  # last 10 turns
        messages = []
        for i in range(start, idx):
            msg_json = self._ctx.get_ns("chat", f"msg_{i}")
            if msg_json:
                try:
                    messages.append(json.loads(msg_json))
                except Exception:
                    pass
        return messages

    # ---- Lifecycle ----

    def start(self):
        """Start the background refresh thread."""
        if self._running:
            return
        self._running = True
        # Do an initial refresh immediately
        self._refresh_all()
        self._refresh_thread = threading.Thread(
            target=self._refresh_loop, daemon=True
        )
        self._refresh_thread.start()

    def stop(self):
        """Stop the background refresh thread."""
        self._running = False
        if self._refresh_thread and self._refresh_thread.is_alive():
            self._refresh_thread.join(timeout=2.0)

    def _refresh_all(self):
        """Run all data providers once."""
        self._refresh_vitals()
        self._refresh_profile()
        self._refresh_medications()
        self._refresh_tasks()

    def _refresh_loop(self):
        """Periodically refresh cached data from source-of-truth stores."""
        while self._running:
            time.sleep(self.REFRESH_INTERVAL)
            if not self._running:
                break
            self._refresh_all()
