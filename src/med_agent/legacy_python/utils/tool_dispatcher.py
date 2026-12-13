"""Tool Dispatcher — event-driven tool dispatch via C++ ToolEventBus.

Replaces the synchronous action loop in agent_node.py with an event-driven
model: each tool action fires as an event, handlers execute asynchronously
on C++ worker threads via std::condition_variable wake-up.

Usage in agent_node.py:
    from utils.tool_dispatcher import ToolDispatcher

    dispatcher = ToolDispatcher()
    dispatcher.set_publishers(capture_pub, med_pub, tts_pub)
    dispatcher.set_stores(vital_store, skin_store)
    dispatcher.set_rag(rag_kb)
    dispatcher.set_long_memory(long_memory)
    dispatcher.set_runtime_ctx(runtime_ctx)

    # In _on_asr():
    actions = result["actions"]
    extra = dispatcher.dispatch_and_wait(actions, timeout_ms=5000)
    if extra:
        result["context_extra"] = (result.get("context_extra") or "") + extra
"""

import json
import threading
import time

import med_agent_cpp


class ActionResult:
    """Result of a tool execution."""
    def __init__(self, tool_name: str, success: bool, data: str = ""):
        self.tool_name = tool_name
        self.success = success
        self.data = data

    def __repr__(self):
        return f"<ActionResult {self.tool_name} ok={self.success}>"


class ToolDispatcher:
    """Manages C++ ToolEventBus and registers Python tool handlers."""

    def __init__(self, worker_threads: int = 4):
        self._bus = med_agent_cpp.ToolEventBus(worker_threads)

        # External dependencies set after construction
        self._capture_pub = None
        self._med_pub = None
        self._tts_pub = None
        self._vital_store = None
        self._skin_store = None
        self._rag = None
        self._long_memory = None
        self._runtime_ctx = None
        self._logger = None
        self._agent_core = None

        # Stats
        self._action_count = 0
        self._lock = threading.Lock()

        # Register built-in tool handlers
        self._register_handlers()

    # ---- Dependency injection ----

    def set_publishers(self, capture_pub, med_pub, tts_pub):
        self._capture_pub = capture_pub
        self._med_pub = med_pub
        self._tts_pub = tts_pub

    def set_stores(self, vital_store, skin_store):
        self._vital_store = vital_store
        self._skin_store = skin_store

    def set_rag(self, rag):
        self._rag = rag

    def set_long_memory(self, long_memory):
        self._long_memory = long_memory

    def set_runtime_ctx(self, ctx):
        self._runtime_ctx = ctx

    def set_logger(self, logger):
        self._logger = logger

    def set_agent_core(self, core):
        self._agent_core = core

    @property
    def bus(self) -> "med_agent_cpp.ToolEventBus":
        return self._bus

    # ---- Handler registration ----

    def _register_handlers(self):
        """Register Python handlers for each tool type on the C++ event bus."""

        # capture_skin: publish to /capture_request (fire-and-forget)
        self._bus.subscribe("capture_skin", self._handle_capture_skin)

        # capture_medication: publish to /medication_request
        self._bus.subscribe("capture_medication", self._handle_capture_medication)

        # query_vitals: query RuntimeContext cache or VitalStore, return as JSON
        self._bus.subscribe("query_vitals", self._handle_query_vitals)

        # search_knowledge: query RAG and return results
        self._bus.subscribe("rag_search", self._handle_rag_search)

        # schedule_reminder: acknowledge the task already persisted by AgentCore
        self._bus.subscribe("schedule_reminder", self._handle_schedule_reminder)

        # emergency_alert: log alert
        self._bus.subscribe("emergency_alert", self._handle_emergency_alert)

        # record_vital: write to VitalStore
        self._bus.subscribe("record_vital", self._handle_record_vital)

        # analyze_glucose: analyze from VitalStore
        self._bus.subscribe("analyze_glucose", self._handle_analyze_glucose)

    # ---- Handler implementations ----

    def _parse_args(self, event: "med_agent_cpp.ToolEvent") -> dict:
        try:
            return json.loads(event.payload) if event.payload else {}
        except Exception:
            return {}

    def _handle_capture_skin(self, event: "med_agent_cpp.ToolEvent") -> str:
        args = self._parse_args(event)
        if self._capture_pub is not None:
            req = json.dumps({
                "action": "capture",
                "body_part": args.get("body_part", "未知"),
                "user_query": args.get("user_query", ""),
                "count": 3,
            }, ensure_ascii=False)
            from std_msgs.msg import String
            self._capture_pub.publish(String(data=req))
            if self._logger:
                self._logger.info(f"[EventBus] capture_skin → /capture_request")
        return json.dumps({"ok": True, "message": "capture triggered"})

    def _handle_capture_medication(self, event: "med_agent_cpp.ToolEvent") -> str:
        args = self._parse_args(event)
        if self._med_pub is not None:
            from std_msgs.msg import String
            self._med_pub.publish(String(data=args.get("user_query", "")))
            if self._logger:
                self._logger.info(f"[EventBus] capture_medication → /medication_request")
        return json.dumps({"ok": True, "message": "medication capture triggered"})

    def _handle_query_vitals(self, event: "med_agent_cpp.ToolEvent") -> str:
        args = self._parse_args(event)
        days = args.get("days", 7)

        if self._runtime_ctx is not None:
            cached = self._runtime_ctx.get_ns("vital", "latest_json")
            if cached is not None:
                return json.dumps({"ok": True, "source": "cache", "data": cached})

        if self._vital_store is not None:
            try:
                from datetime import datetime, timedelta
                records = self._vital_store.query(
                    date_from=(datetime.now() - timedelta(days=days)).isoformat(),
                    limit=20)
                return json.dumps({
                    "ok": True,
                    "source": "sqlite",
                    "records": records if records else [],
                }, ensure_ascii=False, default=str)
            except Exception as e:
                return json.dumps({"ok": False, "error": str(e)})

        return json.dumps({"ok": True, "records": []})

    def _handle_rag_search(self, event: "med_agent_cpp.ToolEvent") -> str:
        args = self._parse_args(event)
        query = args.get("query", "")

        if self._runtime_ctx is not None and query:
            import hashlib
            qhash = hashlib.md5(query.encode()).hexdigest()[:12]
            cached = self._runtime_ctx.get_ns("rag", qhash)
            if cached is not None:
                return json.dumps({"ok": True, "source": "cache", "context": cached})

        if self._rag is not None and query:
            try:
                ctx_str = self._rag.get_context_string(query, top_k=2)
                if self._runtime_ctx is not None and ctx_str:
                    import hashlib
                    qhash = hashlib.md5(query.encode()).hexdigest()[:12]
                    self._runtime_ctx.put_ns("rag", qhash, ctx_str, ttl_seconds=300)
                return json.dumps({
                    "ok": True, "source": "milvus", "context": ctx_str or ""
                })
            except Exception as e:
                return json.dumps({"ok": False, "error": str(e)})

        return json.dumps({"ok": True, "context": ""})

    def _handle_schedule_reminder(self, event: "med_agent_cpp.ToolEvent") -> str:
        args = self._parse_args(event)
        hour = args.get("hour", 8)
        minute = args.get("minute", 0)
        desc = args.get("description", "")
        try:
            scheduled_time = f"{int(hour):02d}:{int(minute):02d}"
        except (TypeError, ValueError):
            return json.dumps({"ok": False, "error": "invalid reminder time"})
        tasks = getattr(self._agent_core, "_task_queue", ())
        task = next((item for item in reversed(tasks)
                     if item.get("time") == scheduled_time
                     and item.get("description") == desc), None)
        if task is None:
            return json.dumps({"ok": False, "error": "reminder not persisted"})
        return json.dumps({
            "ok": True,
            "message": f"提醒已记录: {scheduled_time} — {desc}",
            "task_id": task.get("id"),
        }, ensure_ascii=False)

    def _handle_emergency_alert(self, event: "med_agent_cpp.ToolEvent") -> str:
        if self._logger:
            self._logger.error("EMERGENCY INTENT DETECTED!")
        return json.dumps({"ok": True, "alert": "emergency_logged"})

    def _handle_record_vital(self, event: "med_agent_cpp.ToolEvent") -> str:
        args = self._parse_args(event)
        if self._vital_store is not None:
            try:
                row_id = self._vital_store.insert({
                    "metric_type": args.get("metric_type", ""),
                    "metric_value": str(args.get("value", "")),
                    "context": args.get("context", "casual"),
                    "notes": args.get("notes", ""),
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                })
                return json.dumps({"ok": True, "row_id": row_id})
            except Exception as e:
                return json.dumps({"ok": False, "error": str(e)})

        return json.dumps({"ok": False, "error": "no vital store"})

    def _handle_analyze_glucose(self, event: "med_agent_cpp.ToolEvent") -> str:
        args = self._parse_args(event)
        days = args.get("days", 30)

        if self._vital_store is None:
            return json.dumps({"ok": False, "error": "no vital store"})

        try:
            from datetime import datetime, timedelta
            records = self._vital_store.query(
                date_from=(datetime.now() - timedelta(days=days)).isoformat(),
                limit=100)
            glucose_recs = [
                r for r in records if r.get("metric_type") in (
                    "blood_glucose", "glucose", "血糖"
                )
            ]
            if not glucose_recs:
                return json.dumps({"ok": True, "summary": "无血糖记录"})

            values = []
            for r in glucose_recs:
                try:
                    v = float(r.get("metric_value", 0))
                    values.append(v)
                except (ValueError, TypeError):
                    pass

            if values:
                import statistics
                summary = {
                    "count": len(values),
                    "avg": round(statistics.mean(values), 1),
                    "max": round(max(values), 1),
                    "min": round(min(values), 1),
                    "stdev": round(statistics.stdev(values), 1) if len(values) > 1 else 0,
                }
            else:
                summary = {"count": len(glucose_recs), "note": "无法解析数值"}

            return json.dumps({"ok": True, "summary": summary})
        except Exception as e:
            return json.dumps({"ok": False, "error": str(e)})

    # ---- Public dispatch API ----

    def dispatch(self, actions: list):
        """Fire all actions as events (fire-and-forget). Handlers run on worker threads."""
        for action in actions:
            atype = action.get("type", "")
            if not atype:
                continue
            payload = json.dumps(action, ensure_ascii=False)
            self._bus.fire(atype, payload)
            with self._lock:
                self._action_count += 1

    def dispatch_and_wait(self, actions: list, timeout_ms: int = 5000) -> str:
        """Fire actions as concurrent events, wait for all to complete.

        Returns concatenated context strings from data-producing tools
        (rag_search, query_vitals, analyze_glucose).

        Actions that publish ROS2 messages (capture_skin, capture_medication)
        are fire-and-forget and don't need waiting.
        """
        # Separate blocking (data-producing) from non-blocking (ROS publish) actions
        blocking = []
        for action in actions:
            atype = action.get("type", "")
            if not atype:
                continue
            payload = json.dumps(action, ensure_ascii=False)

            if atype in ("capture_skin", "capture_medication", "emergency_alert",
                         "schedule_reminder"):
                # Fire-and-forget: ROS2 publish triggers downstream nodes
                self._bus.fire(atype, payload)
            else:
                blocking.append((atype, payload))

        if not blocking:
            return ""

        # Fire all blocking actions concurrently
        results = self._bus.fire_batch(blocking, timeout_ms=timeout_ms)

        # Collect context strings
        context_parts = []
        for result in results:
            try:
                data = json.loads(result)
            except Exception:
                continue
            if not data.get("ok"):
                continue
            # Append relevant context data
            source = data.get("source", "")
            if "context" in data and data["context"]:
                context_parts.append(f"[知识库 {source}]\n{data['context']}")
            if "data" in data and data["data"] and source == "cache":
                # Cached vitals — format for LLM
                try:
                    vitals = json.loads(data["data"])
                    lines = [f"{k}: {v}" for k, v in vitals.items()
                             if k not in ("analysis_status",)]
                    if lines:
                        context_parts.append("[体征数据]\n" + "\n".join(lines))
                except Exception:
                    pass
            if "summary" in data and data["summary"]:
                s = data["summary"]
                if isinstance(s, dict):
                    ctx = f"血糖分析: 共{s.get('count',0)}条记录, "
                    ctx += f"均值{s.get('avg','?')}, "
                    ctx += f"最高{s.get('max','?')}, 最低{s.get('min','?')}"
                    context_parts.append(ctx)

        with self._lock:
            self._action_count += len(actions)

        return "\n\n".join(context_parts)

    def get_stats(self) -> list:
        """Return tool execution stats."""
        return self._bus.get_stats()
