#!/usr/bin/env python3
"""Edge Agent ROS2 Node — cerebellum / cerebrum dual-loop medical Agent.

小脑 (Cerebellum): 端侧编排 — 意图/工具/隐私/路由/状态/降级
大脑 (Cerebrum):   推理后端 — 本地 llama-server 或云端 API

ASR → Cerebellum.fast_loop → (可选) Cerebellum.slow_loop → TTS
"""

from __future__ import annotations

import json
import hashlib
import os
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Dict, List

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import QoSProfile, DurabilityPolicy
from std_msgs.msg import String

from utils.agent_core import AgentCore
from utils.cerebellum import Cerebellum, strip_markdown, split_tts_sentences
from utils.cerebrum import DualCerebrum
from utils.confidence_gate import apply_confidence_gate
from utils.dynamic_router import DynamicRouter
from utils.edge_adaptive import (
    EdgeAdaptiveController,
    NetworkMonitor,
    SystemResourceMonitor,
)
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.edge_telemetry import get_telemetry
from utils.large_model_interface import ModelInterface
from utils.long_term_memory import LongTermMemoryManager
from utils.medication_safety_guard import MedicationSafetyGuard
from utils.power_policy import LlamaServerManager, PowerPolicy
from utils.privacy_barrier import PrivacyBarrier
from utils.rag.knowledge_base import KnowledgeBase
from utils.reminder_store import ReminderStore
from utils.human_approval import HumanApprovalGate
from utils.vital_daemon.store import VitalStore
from utils.zero_copy_integration import create_audio_relay


class AgentNode(Node):
    def __init__(self):
        super().__init__("agent_node")

        self.declare_parameter("language", "zh")
        self.declare_parameter("rag_enabled", True)
        self.declare_parameter("rag_top_k", 2)
        self.declare_parameter("long_memory_enabled", False)
        self.declare_parameter("health_advisor_enabled", False)
        self.declare_parameter("max_history_turns", 6)
        self.declare_parameter("llm_mode", "offline")
        self.declare_parameter("stream_enabled", True)
        self.declare_parameter("cascade_enabled", False)
        self.declare_parameter("prefer_offline", True)
        self.declare_parameter("enable_cloud_routing", True)
        self.declare_parameter("privacy_generalize_vitals", True)
        self.declare_parameter("skin_followup_days_low", 14)
        self.declare_parameter("skin_followup_days_medium", 7)
        self.declare_parameter("skin_followup_days_high", 3)
        self.declare_parameter("power_l2_enabled", True)
        self.declare_parameter("power_deep_idle_sec", 600.0)
        self.declare_parameter("power_stop_llama", True)
        self.declare_parameter("power_cloud_first", True)
        self.declare_parameter("llama_host", "127.0.0.1")
        self.declare_parameter("llama_port", 9099)

        self.language = self.get_parameter("language").value
        self.rag_enabled = self.get_parameter("rag_enabled").value
        self.rag_top_k = int(self.get_parameter("rag_top_k").value)
        self.long_memory_enabled = self.get_parameter("long_memory_enabled").value
        self.max_history_turns = int(self.get_parameter("max_history_turns").value)
        self.stream_enabled = bool(self.get_parameter("stream_enabled").value)
        self.cascade_enabled = bool(self.get_parameter("cascade_enabled").value)
        self.prefer_offline = bool(self.get_parameter("prefer_offline").value)
        self.enable_cloud_routing = bool(self.get_parameter("enable_cloud_routing").value)
        self.skin_followup_days = {
            "low": int(self.get_parameter("skin_followup_days_low").value),
            "medium": int(self.get_parameter("skin_followup_days_medium").value),
            "high": int(self.get_parameter("skin_followup_days_high").value),
            "critical": int(self.get_parameter("skin_followup_days_high").value),
        }
        self.power_l2_enabled = bool(self.get_parameter("power_l2_enabled").value)
        self.power_deep_idle_sec = float(self.get_parameter("power_deep_idle_sec").value)
        self._poll_intervals = {"network": 15, "resource": 3}

        self.network_monitor = NetworkMonitor(logger=self.get_logger(), check_interval=15)
        self.resource_monitor = SystemResourceMonitor(logger=self.get_logger(), check_interval=3)
        self.resource_monitor.start()

        self.edge = EdgeAdaptiveController(
            network=self.network_monitor,
            resources=self.resource_monitor,
            policy={
                "prefer_offline": self.prefer_offline,
                "default_model_tier": "local_small",
                "vram_safe": True,
            },
            rag_top_k=self.rag_top_k,
            max_history_turns=self.max_history_turns,
            logger=self.get_logger(),
        )

        ws_root = os.environ.get("MED_AGENT_WS", "")
        if not ws_root:
            try:
                from ament_index_python.packages import get_package_share_directory
                ws_root = os.path.abspath(
                    os.path.join(get_package_share_directory("med_agent"), "..", "..", "..", ".."))
            except Exception:
                ws_root = ""
        llama_host = str(self.get_parameter("llama_host").value)
        llama_port = int(self.get_parameter("llama_port").value)
        self.power = PowerPolicy(
            enabled=self.power_l2_enabled,
            deep_idle_sec=self.power_deep_idle_sec,
            stop_llama=bool(self.get_parameter("power_stop_llama").value),
            cloud_first=bool(self.get_parameter("power_cloud_first").value),
            llama=LlamaServerManager(
                host=llama_host,
                port=llama_port,
                workspace_root=ws_root,
                logger=self.get_logger(),
            ),
            logger=self.get_logger(),
            on_enter_deep_idle=self._on_power_deep_idle,
            on_wake=self._on_power_wake,
        )
        self.edge.set_power_policy(self.power)
        self._power_saved: Dict = {}
        self._local_wake_pending = False

        self.privacy = PrivacyBarrier(
            generalize_vitals=bool(self.get_parameter("privacy_generalize_vitals").value),
            logger=self.get_logger(),
        )
        self.router = DynamicRouter(privacy_barrier=self.privacy, logger=self.get_logger())

        ros_home = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
        runtime_root = os.path.join(ros_home, "med_agent_runtime")
        os.makedirs(runtime_root, exist_ok=True)
        self._hitl_secret = secrets.token_bytes(32)
        secret_path = os.path.join(runtime_root, "hitl_channel_secret")
        secret_tmp = secret_path + ".tmp"
        secret_fd = os.open(secret_tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(secret_fd, 0o600)
        with os.fdopen(secret_fd, "wb") as stream:
            stream.write(self._hitl_secret)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(secret_tmp, secret_path)
        self.state_sync = EdgeCloudStateSync(runtime_root, logger=self.get_logger())
        self.reminder_store = ReminderStore(runtime_root)
        self.approval_gate = HumanApprovalGate(
            os.path.join(runtime_root, "human_approval_audit.jsonl"), ttl_seconds=45)
        if self.reminder_store.recovered_tail:
            self.get_logger().warn("Recovered an incomplete final reminder journal record")

        self.model_client = None
        self._init_model()
        if self.model_client:
            self.network_monitor.set_probe_url(
                os.environ.get("MED_AGENT_CLOUD_PROBE_URL")
                or self.model_client.online_base_url)
        self.network_monitor.start()

        self.knowledge_base = None
        self._kb_active_root = None
        if self.rag_enabled:
            self._init_rag()

        self.long_memory = None
        if self.long_memory_enabled:
            self._init_long_memory()

        self.vital_store = None
        db_path = os.path.join(runtime_root, "vital_records.db")
        if os.path.exists(db_path):
            self.vital_store = VitalStore(db_path)

        self.skin_store = None
        skin_db = os.path.join(runtime_root, "skin_records.db")
        if os.path.exists(skin_db):
            from utils.skin_record_store import SkinRecordStore
            self.skin_store = SkinRecordStore(skin_db, logger=self.get_logger())

        self.agent = AgentCore(
            model_client=self.model_client,
            rag=self.knowledge_base,
            long_memory=self.long_memory,
            vital_store=self.vital_store,
            skin_store=self.skin_store,
            logger=self.get_logger(),
            use_function_calling=False,
            medication_guard=MedicationSafetyGuard(
                audit_log_path=os.path.join(runtime_root, "medication_safety_audit.jsonl"),
                logger=self.get_logger(),
            ),
            reminder_store=self.reminder_store,
            approval_gate=self.approval_gate,
        )

        self.cerebrum = DualCerebrum(self.model_client, logger=self.get_logger())
        self.cerebellum = Cerebellum(
            agent_core=self.agent,
            cerebrum=self.cerebrum,
            router=self.router,
            privacy=self.privacy,
            state_sync=self.state_sync,
            edge_controller=self.edge,
            knowledge_base=self.knowledge_base,
            language=self.language,
            enable_cloud_routing=self.enable_cloud_routing,
            stream_enabled=self.stream_enabled,
            cascade_enabled=self.cascade_enabled,
            logger=self.get_logger(),
        )

        self._init_tool_dispatcher()

        self._asr_sub = self.create_subscription(String, "/asr_result", self._on_asr, 10)
        self._asr_interrupt_sub = self.create_subscription(
            String, "/asr_interrupt", self._on_asr_interrupt, 10)
        self._power_wake_sub = self.create_subscription(
            String, "/power_wake", self._on_power_wake_msg, 10)
        self._vision_sub = self.create_subscription(
            String, "/vision_analysis_result", self._on_vision_result, 10)
        self._rag_status_sub = self.create_subscription(
            String, "/rag_manager/status", self._on_rag_status, 10)
        self._timeline_sub = self.create_subscription(
            String, "/health_event_timeline", self._on_health_timeline, 10)
        self._speech_continue_sub = self.create_subscription(
            String, "/speech_continue_request", self._on_speech_continue, 10)
        self._hitl_approval_sub = self.create_subscription(
            String, "/hitl_approval", self._on_hitl_approval, 10)

        self._tts_pub = self.create_publisher(String, "/tts_text_input", 10)
        self._sentence_pub = self.create_publisher(String, "/tts_sentence_input", 20)
        self._speech_detail_pub = self.create_publisher(
            String, "/speech_detail_available", 10)
        self._text_pub = self.create_publisher(String, "/text_response", 10)
        self._sources_pub = self.create_publisher(String, "/rag_sources", 10)
        self._status_pub = self.create_publisher(String, "/edge_agent_status", 10)
        self._route_pub = self.create_publisher(String, "/edge_route_decision", 10)
        self._task_done_pub = self.create_publisher(String, "/task_done", 10)
        self._voice_task_done_pub = self.create_publisher(String, "/voice_task_done", 10)
        self._capture_pub = self.create_publisher(String, "/capture_request", 10)
        self._med_pub = self.create_publisher(String, "/medication_request", 10)
        self._reminder_card_pub = self.create_publisher(String, "/reminder_card", 10)
        self._hitl_request_pub = self.create_publisher(
            String, "/hitl_approval_request",
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self._hitl_result_pub = self.create_publisher(String, "/hitl_approval_result", 10)
        self._med_safety_pub = self.create_publisher(String, "/medication_safety_request", 10)
        self._vital_sample_pub = self.create_publisher(String, "/vital_sample", 30)
        self._health_event_pub = self.create_publisher(String, "/health_event_input", 30)
        self._cascade_pub = self.create_publisher(String, "/cascade_verify_request", 10)
        self.create_subscription(String, "/medication_safety_decision", self._on_medication_decision, 10)
        self.create_subscription(String, "/cascade_verify_result", self._on_cascade_result, 10)

        self._dispatcher.set_publishers(
            self._capture_pub, self._med_pub, self._tts_pub)

        self._stream_cancelled = threading.Event()
        self._stream_thread = None
        self._speech_detail_text = ""
        self._speech_detail_turn_id = None
        self._busy_lock = threading.Lock()
        self._last_route = None
        self._session_phase = "idle"
        self.telemetry = get_telemetry(64)

        self._reminder_timer = self.create_timer(60.0, self._check_reminders)
        self._hitl_expiry_timer = self.create_timer(1.0, self._expire_hitl)
        self._status_timer = self.create_timer(5.0, self._publish_status)
        self._power_timer = self.create_timer(15.0, self._power_tick)

        self.get_logger().info(
            "Dual-loop Agent ready — Cerebellum(runtime) + Cerebrum(local|cloud) "
            f"(cloud_routing={self.enable_cloud_routing}, rag_k≤{self.rag_top_k}, "
            f"power_l2={self.power_l2_enabled}, deep_idle={self.power_deep_idle_sec}s)"
        )

    # ---- init helpers ----

    def _init_model(self):
        try:
            llm_mode_param = str(self.get_parameter("llm_mode").value)
            self.model_client = ModelInterface(logger=self.get_logger())
            if llm_mode_param == "online":
                self.model_client.llm_mode = "online"
            elif self.prefer_offline:
                self.model_client.llm_mode = "offline"
            else:
                self.model_client.llm_mode = llm_mode_param
            self.model_client.init_llm()
            self.model_client.init_language(self.language)
            self.model_client.init_messages()
            self.get_logger().info(
                f"Cerebrum model ready mode={self.model_client.llm_mode} "
                f"platform={self.model_client.online_platform if self.model_client.llm_mode == 'online' else self.model_client.offline_platform}"
            )
        except Exception as e:
            self.get_logger().error(f"Failed to init ModelInterface: {e}")
            self.model_client = None

    def _init_rag(self):
        try:
            ros_home = os.environ.get("ROS_HOME", os.path.expanduser("~/.ros"))
            active_root = os.path.join(ros_home, "med_agent_runtime", "rag_active")
            override_kb_dir = os.environ.get("MED_AGENT_KB_DIR")
            if override_kb_dir:
                if not os.path.isdir(override_kb_dir):
                    raise FileNotFoundError(f"MED_AGENT_KB_DIR: {override_kb_dir}")
                kb_dir = override_kb_dir
                persist_dir = os.environ.get("MED_AGENT_RAG_INDEX_DIR") or os.path.join(
                    ros_home, "med_agent_runtime", "rag_index")
            elif os.path.islink(active_root) or os.path.exists(
                    os.path.join(active_root, "metadata.yaml")):
                kb_dir = os.path.join(active_root, "documents")
                persist_dir = os.path.join(active_root, "index")
            else:
                from ament_index_python.packages import get_package_share_directory
                pkg_share = get_package_share_directory("med_agent")
                kb_dir = os.path.join(pkg_share, "knowledge_base")
                if not os.path.isdir(kb_dir):
                    kb_dir = os.path.join(
                        os.path.dirname(__file__), "..", "knowledge_base")
                persist_dir = os.path.join(ros_home, "med_agent_runtime", "rag_index")
            self._ensure_runtime_graph(kb_dir, active_root, override_kb_dir)
            self._kb_active_root = active_root
            self.knowledge_base = KnowledgeBase(
                kb_dir=kb_dir, persist_dir=persist_dir,
                top_k=self.rag_top_k, logger=self.get_logger())
            self.knowledge_base.init()
            self.knowledge_base.build()
            self.get_logger().info(f"RAG ready (kb_dir={kb_dir})")
        except Exception as e:
            self.get_logger().warn(f"RAG init failed: {e}")
            self.knowledge_base = None

    def _ensure_runtime_graph(self, kb_dir: str, active_root: str, override_kb_dir: str | None):
        """Validate graph ownership without mixing unrelated KB sources.

        An OTA active KB is an independently versioned package.  A packaged
        graph must never be copied into it implicitly: that would make graph
        evidence appear to come from documents with a different provenance.
        Graph fusion is enabled only when the active package itself contains
        ``documents/medical_graph.json``.  The packaged graph is used naturally
        when no active package is configured, because ``_init_rag`` then points
        directly at the packaged knowledge-base directory.
        """
        if override_kb_dir:
            return
        if os.path.islink(active_root) or os.path.exists(active_root):
            graph_path = os.path.join(kb_dir, "medical_graph.json")
            if not os.path.isfile(graph_path):
                self.get_logger().warning(
                    f"Knowledge graph disabled for active KB (package-owned file missing): {graph_path}")

    def _init_long_memory(self):
        try:
            memory_root = os.path.join(
                os.environ.get("ROS_HOME", os.path.expanduser("~/.ros")),
                "med_agent_runtime", "long_memory")
            self.long_memory = LongTermMemoryManager(
                memory_root=memory_root, logger=self.get_logger())
            self.get_logger().info("Long-term memory ready")
        except Exception as e:
            self.get_logger().warn(f"Long memory init failed: {e}")

    def _init_tool_dispatcher(self):
        from utils.tool_dispatcher import ToolDispatcher

        self._dispatcher = ToolDispatcher(worker_threads=2)
        self._dispatcher.set_stores(self.vital_store, self.skin_store)
        self._dispatcher.set_rag(self.knowledge_base)
        self._dispatcher.set_long_memory(self.long_memory)
        self._dispatcher.set_runtime_ctx(self.agent.runtime_ctx)
        self._dispatcher.set_logger(self.get_logger())
        self._dispatcher.set_agent_core(self.agent)
        self._pcm_relay = create_audio_relay(max_frames=4)
        self.get_logger().info("ToolDispatcher + ZeroCopyRelay ready (cerebellum tools)")

    def _on_rag_status(self, msg):
        try:
            data = json.loads(msg.data) if msg.data else {}
        except json.JSONDecodeError:
            data = {"status": msg.data}
        if data.get("status") != "switched":
            return
        self.get_logger().info("RAG KB switched — reloading")
        try:
            if self._kb_active_root:
                kb_dir = os.path.join(self._kb_active_root, "documents")
                persist_dir = os.path.join(self._kb_active_root, "index")
                self._ensure_runtime_graph(kb_dir, self._kb_active_root, None)
                self.knowledge_base = KnowledgeBase(
                    kb_dir=kb_dir, persist_dir=persist_dir,
                    top_k=self.rag_top_k, logger=self.get_logger())
                self.knowledge_base.init()
                self.knowledge_base.build()
                self.agent.rag = self.knowledge_base
                self.cerebellum.kb = self.knowledge_base
                self._dispatcher.set_rag(self.knowledge_base)
        except Exception as e:
            self.get_logger().error(f"RAG reload failed: {e}")

    def _on_health_timeline(self, msg):
        try:
            data = json.loads(msg.data)
            if not isinstance(data, dict):
                raise ValueError("health timeline message must be an object")
            packet = data.get("context_packet")
            if packet is not None and not self.cerebellum.set_health_event_packet(packet):
                self.get_logger().warn("health timeline context packet rejected")
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            self.get_logger().warn(f"invalid health timeline message: {exc}")

    def _set_phase(self, phase: str, **extra):
        self._session_phase = phase
        try:
            self.telemetry.emit("session", phase=phase, **extra)
        except Exception:
            pass

    # ---- main callback: cerebellum dual-loop ----

    def _on_power_wake_msg(self, msg):
        reason = (msg.data or "wake").strip() or "wake"
        self.power.touch(reason=reason)

    def _on_asr_interrupt(self, msg):
        if not (msg.data or "").strip():
            return
        old_turn_id = getattr(self, "_active_tts_turn_id", None)
        self._cancel_stream()
        if old_turn_id:
            # Stop and new start travel through one ordered ROS publisher.
            self._sentence_pub.publish(String(data=f"__STREAM_STOP__:{old_turn_id}"))
        self._on_asr(msg)

    def _on_asr(self, msg):
        user_text = (msg.data or "").strip()
        if not user_text:
            return
        self._speech_detail_text = ""
        self._speech_detail_turn_id = None
        self._speech_detail_pub.publish(String(data=json.dumps({"available": False})))
        self.power.touch(reason="asr")
        turn_id = uuid.uuid4().hex
        turn_started_at = time.monotonic()
        input_hash = hashlib.sha256(user_text.encode("utf-8")).hexdigest()
        def finish_turn(tts_expected=True):
            self._task_done_pub.publish(String(data="done"))
            self._voice_task_done_pub.publish(String(data=json.dumps({
                "turn_id": turn_id, "started_at": turn_started_at,
                "input_hash": input_hash, "input_text": user_text,
                "tts_expected": tts_expected,
            })))
        decision = HumanApprovalGate.voice_decision(user_text)
        pending = self.approval_gate.pending()
        if decision is not None and pending is not None:
            if "voice" not in pending.get("channels", []):
                reply = "这条用药提醒需要在网页控制端核对确认。"
            else:
                resolved = self._resolve_hitl(pending["request_id"], decision, "voice")
                reply = ("好的，提醒已设置。" if resolved.get("status") == "executed"
                         else "好的，已取消这条提醒。" if resolved.get("status") == "rejected"
                         else "这条确认已失效，请重新发起提醒。")
            self._tts_pub.publish(String(data=reply))
            self._text_pub.publish(String(data=reply))
            finish_turn(True)
            return
        self.get_logger().info(f"ASR → Cerebellum: {user_text[:80]}")
        self._set_phase("listening", source="asr")

        if user_text in ("继续上次对话", "恢复会话", "resume"):
            self._handle_resume()
            finish_turn(False)
            self._set_phase("idle")
            return
        if user_text in ("保存会话", "save session"):
            self._handle_save()
            finish_turn(False)
            self._set_phase("idle")
            return

        if not self._busy_lock.acquire(blocking=False):
            self.get_logger().warn("Cerebellum busy — cancel and accept new turn")
            self._cancel_stream()
            self._busy_lock.acquire()

        try:
            self._cancel_stream()
            self._active_tts_turn_id = turn_id
            self._sentence_pub.publish(String(data=f"__STREAM_START__:{turn_id}"))
            fast = self.cerebellum.fast_loop(
                user_text, dispatch_actions=self._dispatch_actions)
            self._publish_runtime_requests(getattr(fast, "agent_result", None) or {})
            self.get_logger().info(
                f"fast_loop handled={fast.handled} intent={fast.intent} "
                f"actions={len(fast.actions)}")

            if fast.handled:
                self._set_phase("speaking", intent=fast.intent, loop="fast")
                conf = {"confidence": "high", "confidence_score": 1.0}
                if fast.intent not in ("emergency", "reminder_set", "skin_check"):
                    conf = {"confidence": "medium", "confidence_score": 0.5}
                speech_text = fast.tts_text or fast.response_text
                tts_g, disp, _m = apply_confidence_gate(
                    speech_text, conf, language=self.language)
                if fast.response_text and fast.response_text != speech_text:
                    _, disp, _ = apply_confidence_gate(
                        fast.response_text, conf, language=self.language)
                speak = strip_markdown(tts_g or fast.tts_text)
                self._sentence_pub.publish(String(data=speak))
                self._sentence_pub.publish(String(data=f"__STREAM_END__:{turn_id}"))
                if fast.response_text:
                    self._text_pub.publish(String(data=disp or fast.response_text))
                reminder = next((action for action in fast.actions
                                 if action.get("type") == "schedule_reminder"), None)
                approval = fast.agent_result.get("approval_request")
                if approval:
                    self._hitl_request_pub.publish(String(data=json.dumps(
                        approval, ensure_ascii=False)))
                if reminder:
                    self._reminder_card_pub.publish(String(data=json.dumps({
                        "kind": "reminder",
                        "title": "用药提醒" if "药" in reminder.get("description", "") else "定时提醒",
                        "body": fast.response_text,
                        "time": f"{reminder['hour']:02d}:{reminder['minute']:02d}",
                        "description": reminder.get("description", ""),
                    }, ensure_ascii=False)))
                safety = fast.agent_result.get("medication_safety") or {}
                self.agent.record_turn(
                    user_text, fast.response_text or fast.tts_text,
                    allow_derived_actions=(safety.get("allowed", True)
                                           and safety.get("audited", True)))
                finish_turn(bool(speak))
                self._set_phase("idle", intent=fast.intent)
                self._publish_status()
                return

            # Slow loop in background: cerebellum dispatches cerebrum
            self._set_phase("thinking", intent=fast.intent, loop="slow")
            self._stream_cancelled = threading.Event()
            cancel_event = self._stream_cancelled
            self._stream_thread = threading.Thread(
                target=self._run_slow_loop,
                args=(user_text, fast, turn_id, turn_started_at, input_hash,
                      cancel_event),
                daemon=True,
            )
            self._stream_thread.start()
        finally:
            self._busy_lock.release()

    def _resolve_hitl(self, request_id: str, approved: bool, channel: str):
        result = self.agent.resolve_reminder_approval(request_id, approved, channel)
        if result.get("status") in ("executed", "rejected", "execution_failed", "expired"):
            self._hitl_request_pub.publish(String(data=json.dumps({
                "request_id": request_id, "cleared": True,
            })))
        self._hitl_result_pub.publish(String(data=json.dumps(result, ensure_ascii=False)))
        if result.get("status") == "executed":
            self._reminder_card_pub.publish(String(data=json.dumps({
                "kind": "reminder", "title": "定时提醒已确认",
                "body": "提醒已写入设备", "time": "",
                "description": result.get("payload", {}).get("description", ""),
            }, ensure_ascii=False)))
        return result

    def _expire_hitl(self):
        try:
            expired = self.approval_gate.expire()
            if expired:
                self._hitl_request_pub.publish(String(data=json.dumps({
                    "request_id": expired["request_id"], "cleared": True,
                })))
                self._hitl_result_pub.publish(String(data=json.dumps({
                    "request_id": expired["request_id"], "status": "expired",
                }, ensure_ascii=False)))
        except OSError as exc:
            self.get_logger().error(f"HITL expiry audit failed: {exc}")

    def _on_hitl_approval(self, msg):
        try:
            data = json.loads(msg.data or "{}")
            request_id = str(data.get("request_id", ""))
            channel = str(data.get("channel", "web"))
            approved = data.get("approved")
            signed = HumanApprovalGate.verify_web_decision(
                self._hitl_secret, request_id, approved,
                data.get("signature", "")) if isinstance(approved, bool) else False
            if request_id and channel == "web" and signed:
                result = self._resolve_hitl(request_id, approved, channel)
                status_text = {
                    "executed": "确认成功，提醒已保存。",
                    "rejected": "提醒已取消。",
                    "expired": "确认已过期，请重新发起。",
                    "stale": "确认已失效，请重新发起。",
                }.get(result.get("status"), "确认没有生效，请检查后重试。")
                self._tts_pub.publish(String(data=status_text))
                self._text_pub.publish(String(data=status_text))
            elif request_id:
                self.get_logger().warn("rejected unsigned HITL web decision")
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            self.get_logger().warn(f"invalid HITL approval: {exc}")

    def _run_slow_loop(self, user_text: str, fast, turn_id=None,
                       turn_started_at=None, input_hash=None, cancel_event=None):
        try:
            cancel_event = cancel_event or self._stream_cancelled
            turn_id = turn_id or getattr(self, "_active_tts_turn_id", None)
            spoke = {"n": 0}

            def local_ready():
                if not self._local_wake_pending:
                    return True
                ready = self.power.llama.wait_until_ready(timeout_sec=40.0)
                if ready:
                    self._local_wake_pending = False
                return ready

            def on_chunk(text: str):
                if (text and not cancel_event.is_set()
                        and turn_id == getattr(self, "_active_tts_turn_id", None)):
                    if spoke["n"] == 0:
                        self._set_phase("speaking", loop="slow")
                    spoke["n"] += 1
                    self._sentence_pub.publish(String(data=text))

            def on_context_ready(sources, confidence, route):
                if not sources:
                    return
                self._sources_pub.publish(String(data=json.dumps({
                    "phase": "retrieved",
                    "sources": sources,
                    "confidence": confidence.get("confidence", "low"),
                    "confidence_score": confidence.get("confidence_score", 0.0),
                    "route": route,
                }, ensure_ascii=False)))

            slow = self.cerebellum.slow_loop(
                user_text,
                fast,
                on_tts_chunk=on_chunk,
                on_context_ready=on_context_ready,
                cancel_check=cancel_event.is_set,
                network_quality_fn=self.network_monitor.get_network_quality,
                local_ready_fn=local_ready,
            )

            if (cancel_event.is_set()
                    or turn_id != getattr(self, "_active_tts_turn_id", None)):
                self._set_phase("idle", reason="cancelled")
                return

            if slow.gated and slow.confidence.get("confidence") == "low" and slow.streamed:
                self._sentence_pub.publish(
                    String(data="以下内容仅供参考，不能替代专业医疗意见。"))
            end_marker = (f"__STREAM_END__:{turn_id}" if turn_id
                          else "__STREAM_END__")
            self._sentence_pub.publish(String(data=end_marker))

            if slow.display_text:
                self._text_pub.publish(String(data=slow.display_text))
            self._speech_detail_text = slow.speech_detail
            self._speech_detail_turn_id = turn_id if slow.speech_detail else None
            self._speech_detail_pub.publish(String(data=json.dumps({
                "available": bool(slow.speech_detail),
                "turn_id": self._speech_detail_turn_id,
            })))

            self._last_route = slow.route
            self.telemetry.emit(
                "route",
                target=slow.route.get("target") if isinstance(slow.route, dict) else None,
                backend=slow.backend_used,
            )
            for h in (slow.handoffs or []):
                self.telemetry.emit("handoff", detail=h)
            self._route_pub.publish(
                String(data=json.dumps(slow.route, ensure_ascii=False)))
            if self.cascade_enabled and slow.text:
                evidence = []
                for source in slow.rag_sources or []:
                    if isinstance(source, dict):
                        evidence.append(str(source.get("content", ""))[:500])
                self._publish_json(self._cascade_pub, {
                    "text": slow.text,
                    "confidence": float((slow.confidence or {}).get("confidence_score", 0) or 0),
                    "evidence": evidence,
                    "source": slow.backend_used or "edge",
                })

            self._sources_pub.publish(String(data=json.dumps({
                "phase": "complete",
                "sources": slow.rag_sources,
                "confidence": slow.confidence.get("confidence", "low"),
                "confidence_score": slow.confidence.get("confidence_score", 0.0),
                "gated": slow.gated,
                "execution_target": slow.backend_used,
                "cerebrum_backend": slow.backend_used,
                "architecture": Cerebellum.ARCHITECTURE,
                "route": slow.route,
                "handoffs": slow.handoffs,
                "resource_level": slow.qos.get("resource_level"),
                "memory_available_mb": slow.qos.get("memory_available_mb"),
                "network_status": slow.qos.get("network_status"),
                "network_quality": slow.qos.get("network_quality"),
                "rag_top_k": slow.qos.get("rag_top_k"),
                "streaming_used": slow.streamed,
                "state_sync": self.state_sync.get_public_status(),
            }, ensure_ascii=False)))

            self._task_done_pub.publish(String(data="done"))
            if turn_id and hasattr(self, "_voice_task_done_pub"):
                self._voice_task_done_pub.publish(String(data=json.dumps({
                    "turn_id": turn_id, "started_at": turn_started_at,
                    "input_hash": input_hash, "input_text": user_text,
                    "tts_expected": bool(spoke["n"]),
                })))
            self._set_phase("idle", backend=slow.backend_used)
            self._publish_status()
        except Exception as e:
            if cancel_event is not None and cancel_event.is_set():
                return
            self.get_logger().error(f"slow_loop error: {e}")
            self.state_sync.fail_task(str(e))
            self._set_phase("error", error=str(e)[:80])
            self._task_done_pub.publish(String(data="done"))
            if turn_id and hasattr(self, "_voice_task_done_pub"):
                self._voice_task_done_pub.publish(String(data=json.dumps({
                    "turn_id": turn_id, "started_at": turn_started_at,
                    "input_hash": input_hash, "input_text": user_text,
                    "tts_expected": bool(locals().get("spoke", {}).get("n")),
                })))
            self._set_phase("idle")
            self._publish_status()

    def _publish_json(self, publisher, payload):
        publisher.publish(String(data=json.dumps(payload, ensure_ascii=False, default=str)))

    def _publish_runtime_requests(self, agent_result: dict):
        request = agent_result.get("medication_safety_request")
        if request:
            self._publish_json(self._med_safety_pub, request)
        for sample in agent_result.get("vital_samples") or []:
            self._publish_json(self._vital_sample_pub, sample)
        for event in agent_result.get("health_events") or []:
            self._publish_json(self._health_event_pub, event)

    def _on_medication_decision(self, msg):
        self.get_logger().info(f"medication safety decision: {msg.data[:180]}")

    def _on_cascade_result(self, msg):
        self.get_logger().info(f"cascade verify result: {msg.data[:180]}")

    def _cancel_stream(self):
        active = self._stream_thread is not None and self._stream_thread.is_alive()
        already_cancelled = self._stream_cancelled.is_set()
        self._stream_cancelled.set()
        if active and not already_cancelled:
            turn_id = getattr(self, "_active_tts_turn_id", None)
            marker = f"__STREAM_END__:{turn_id}" if turn_id else "__STREAM_END__"
            self._sentence_pub.publish(String(data=marker))

    def _on_speech_continue(self, msg):
        if (not self._speech_detail_text or not self._speech_detail_turn_id
                or msg.data != self._speech_detail_turn_id):
            return
        detail = self._speech_detail_text
        self._speech_detail_text = ""
        self._speech_detail_turn_id = None
        self._speech_detail_pub.publish(String(data=json.dumps({"available": False})))
        playback_id = uuid.uuid4().hex
        self._sentence_pub.publish(String(data=f"__STREAM_START__:{playback_id}"))
        for chunk in split_tts_sentences(detail):
            self._sentence_pub.publish(String(data=chunk))
        self._sentence_pub.publish(String(data=f"__STREAM_END__:{playback_id}"))

    def _dispatch_actions(self, actions: list) -> str:
        if not actions or self._dispatcher is None:
            return ""
        try:
            return self._dispatcher.dispatch_and_wait(actions, timeout_ms=4000)
        except Exception as e:
            self.get_logger().warn(f"Tool dispatch error: {e}")
            return ""

    def _on_vision_result(self, msg):
        try:
            data = json.loads(msg.data) if msg.data else {}
        except json.JSONDecodeError:
            return
        if (data.get("status") != "ok" or data.get("image_usable") is not True
                or data.get("record_id") is None):
            return
        body_part = data.get("body_part", "皮肤")
        risk = str(data.get("risk_level", "low")).lower()
        days = self.skin_followup_days.get(risk, self.skin_followup_days["low"])
        due = datetime.now() + timedelta(days=days)
        desc = f"请复查观察{body_part}皮肤变化（上次风险标记：{risk}）"
        self.agent.schedule_absolute_task(
            description=desc,
            due_at=due,
            meta={"type": "skin_followup", "body_part": body_part, "risk_level": risk},
        )
        note = f"已为您安排{days}天后复查观察{body_part}。"
        if risk in ("high", "critical"):
            note = f"建议尽快就医，并已安排{days}天内复查观察{body_part}。"
        self.get_logger().info(f"Skin follow-up scheduled: {desc} @ {due.isoformat()}")
        self._text_pub.publish(String(data=note))

    def _is_session_busy(self) -> bool:
        if self._session_phase in ("listening", "thinking", "speaking"):
            return True
        t = self._stream_thread
        return t is not None and t.is_alive()

    def _power_tick(self):
        try:
            ev = self.power.tick(self._session_phase, self._is_session_busy())
            if ev and ev.get("event") == "enter_deep_idle":
                self.telemetry.emit("power", **ev)
                self._publish_status()
        except Exception as e:
            self.get_logger().warn(f"power_tick: {e}")

    def _on_power_deep_idle(self, info: Dict):
        self._power_saved = {
            "prefer_offline": self.prefer_offline,
            "enable_cloud_routing": self.enable_cloud_routing,
            "edge_prefer_offline": self.edge.policy.get("prefer_offline"),
            "llm_mode": getattr(self.model_client, "llm_mode", None),
            "poll_network": self._poll_intervals["network"],
            "poll_resource": self._poll_intervals["resource"],
        }
        self.prefer_offline = False
        self.edge.policy["prefer_offline"] = False
        self.cerebellum.enable_cloud_routing = True
        if bool(self.get_parameter("power_cloud_first").value):
            self.enable_cloud_routing = True
            if self.model_client and hasattr(self.model_client, "switch_execution_target"):
                try:
                    self.model_client.switch_execution_target("cloud")
                except Exception:
                    pass
            self.cerebrum.activate("cloud")
        self.network_monitor.set_check_interval(60)
        self.resource_monitor.set_check_interval(15)
        self._poll_intervals = {"network": 60, "resource": 15}
        try:
            self.state_sync.write_checkpoint(reason="deep_idle", force=True)
        except Exception:
            pass
        self.telemetry.emit("power", **info)

    def _on_power_wake(self, info: Dict):
        self._local_wake_pending = bool(info.get("llama_starting"))
        saved = self._power_saved or {}
        if saved:
            self.prefer_offline = saved.get("prefer_offline", self.prefer_offline)
            self.enable_cloud_routing = saved.get(
                "enable_cloud_routing", self.enable_cloud_routing)
            if saved.get("edge_prefer_offline") is not None:
                self.edge.policy["prefer_offline"] = saved["edge_prefer_offline"]
            self.cerebellum.enable_cloud_routing = self.enable_cloud_routing
            if self.model_client and saved.get("llm_mode"):
                try:
                    target = "offline" if saved["llm_mode"] == "offline" else "cloud"
                    if hasattr(self.model_client, "switch_execution_target"):
                        self.model_client.switch_execution_target(
                            "local" if target == "offline" else "cloud")
                    else:
                        self.model_client.llm_mode = saved["llm_mode"]
                except Exception:
                    pass
            self.cerebrum.prefer_local()
        self.network_monitor.set_check_interval(saved.get("poll_network", 15))
        self.resource_monitor.set_check_interval(saved.get("poll_resource", 3))
        self._poll_intervals = {
            "network": saved.get("poll_network", 15),
            "resource": saved.get("poll_resource", 3),
        }
        self._power_saved = {}
        self.telemetry.emit("power", **info)

    def _publish_status(self):
        arch = self.cerebellum.architecture_status()
        decision = arch.get("qos") or self.edge.decide()
        # Merge full edge decide for web gauges
        full_qos = self.edge.decide()
        payload = {
            "role": "edge_agent",
            "architecture": Cerebellum.ARCHITECTURE,
            "session_phase": self._session_phase,
            **full_qos,
            "rag_enabled": self.rag_enabled,
            "pending_tasks": len(getattr(self.agent, "_task_queue", [])),
            "last_route": self._last_route or arch.get("last_route"),
            "state_sync": self.state_sync.get_public_status(),
            "cloud_routing": self.enable_cloud_routing,
            "cerebellum": arch.get("cerebellum"),
            "cerebrum": arch.get("cerebrum"),
            "last_slow": arch.get("last_slow"),
            "telemetry": self.telemetry.recent(16),
            "power": self.power.public_status(),
        }
        self._status_pub.publish(String(data=json.dumps(payload, ensure_ascii=False)))

    def _check_reminders(self):
        for task in self.agent.get_due_tasks():
            desc = task.get("description", "该执行计划任务了")
            self.get_logger().info(f"Reminder due: {desc[:50]}")
            self._sentence_pub.publish(String(data=f"提醒：{desc}"))
            self._sentence_pub.publish(String(data="__STREAM_END__"))
            try:
                self.agent.mark_task_fired(task)
            except OSError as exc:
                self.get_logger().error(f"reminder fired event not persisted: {exc}")

    def _handle_resume(self):
        root = os.path.join(
            os.environ.get("ROS_HOME", os.path.expanduser("~/.ros")),
            "med_agent_runtime", "long_memory")
        sessions = self.agent.list_sessions(root)
        if sessions:
            ok = self.agent.load_session(sessions[0]["file"])
            msg = f"已恢复上次对话（{sessions[0]['turns']} 轮）。" if ok else "恢复失败。"
        else:
            msg = "没有找到历史会话。"
        self._tts_pub.publish(String(data=msg))

    def _handle_save(self):
        path = self.agent.save_session()
        turns = len(self.agent._conversation_history) // 2
        msg = f"会话已保存，共 {turns} 轮对话。" if path else "保存失败。"
        self._tts_pub.publish(String(data=msg))

    def destroy_node(self):
        try:
            self.network_monitor.stop()
            self.resource_monitor.stop()
        except Exception:
            pass
        if self.agent and self.agent._conversation_history:
            self.agent.save_session()
        super().destroy_node()


def main(args=None):
    rclpy.init(args=args)
    node = AgentNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
