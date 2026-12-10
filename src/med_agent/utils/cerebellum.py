"""Cerebellum — on-device Agent runtime (fast loop + slow loop orchestration).

小脑 = 端侧 Agent「操作系统」：
  意图/工具、隐私脱敏、智能路由、弱网弹性、端云状态同步、置信度门控、
  以及在需要时点名调用大脑（DualCerebrum）。

不负责把大段自然语言「想出来」——那是大脑的事。
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from utils.cerebrum import CerebrumResult, DualCerebrum
from utils.cascade_router import Answer, AnswerVerifier
from utils.confidence_gate import apply_confidence_gate, split_spoken_detail
from utils.dynamic_router import DynamicRouter, RouteDecision
from utils.edge_cloud_state import EdgeCloudStateSync, SagaPhase
from utils.medication_safety_guard import medication_advice_requires_review
from utils.privacy_barrier import PrivacyBarrier


def strip_markdown(text: str) -> str:
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    text = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", text)
    text = re.sub(r"^[\s]*[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def split_tts_sentences(text: str, max_chars: int = 96) -> List[str]:
    """Split already-gated speech into readable queue-sized chunks."""
    clean = strip_markdown(text)
    if not clean:
        return []
    parts = re.split(r"(?<=[。！？；\n])", clean)
    chunks: List[str] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if len(part) <= max_chars:
            chunks.append(part)
            continue
        # Keep sentence punctuation and order while bounding long TTS requests.
        while len(part) > max_chars:
            cut = part.rfind("，", 0, max_chars + 1)
            if cut < max_chars // 2:
                cut = max_chars - 1
            chunks.append(part[:cut + 1].strip())
            part = part[cut + 1:].strip()
        if part:
            chunks.append(part)
    return chunks


@dataclass
class FastLoopResult:
    """小脑快环：不调用大脑即可结案（工具话术 / 提醒 / 皮肤触发等）。"""

    handled: bool
    intent: str = "general_chat"
    actions: List[Dict] = field(default_factory=list)
    response_text: str = ""
    tts_text: str = ""
    agent_result: Dict = field(default_factory=dict)
    extra_context: str = ""
    skip_cerebrum: bool = False  # skin capture etc. continues in other nodes


@dataclass
class SlowLoopResult:
    """小脑慢环：组包 → 路由 →（脱敏）→ 大脑推理 → 门控 / 兜底。"""

    text: str
    tts_text: str
    display_text: str
    backend_used: str
    route: Dict[str, Any]
    qos: Dict[str, Any]
    confidence: Dict[str, Any]
    rag_sources: List[Dict] = field(default_factory=list)
    gated: bool = False
    handoffs: List[str] = field(default_factory=list)
    streamed: bool = False
    speech_detail: str = ""
    error: Optional[str] = None

    def to_status(self) -> Dict[str, Any]:
        return {
            "backend_used": self.backend_used,
            "route": self.route,
            "gated": self.gated,
            "handoffs": self.handoffs,
            "streamed": self.streamed,
            "error": self.error,
        }


class Cerebellum:
    """Dual-loop Agent runtime living on the edge device."""

    ARCHITECTURE = "cerebellum_cerebrum_dual_loop"

    def __init__(
        self,
        agent_core,
        cerebrum: DualCerebrum,
        router: DynamicRouter,
        privacy: PrivacyBarrier,
        state_sync: EdgeCloudStateSync,
        edge_controller,
        knowledge_base=None,
        *,
        language: str = "zh",
        enable_cloud_routing: bool = True,
        stream_enabled: bool = True,
        cascade_enabled: bool = False,
        logger=None,
    ):
        self.agent = agent_core
        self.cerebrum = cerebrum
        self.router = router
        self.privacy = privacy
        self.state_sync = state_sync
        self.edge = edge_controller
        self.kb = knowledge_base
        self.language = language
        self.enable_cloud_routing = enable_cloud_routing
        self.stream_enabled = stream_enabled
        self.cascade_enabled = cascade_enabled
        self.cascade_verifier = AnswerVerifier()
        self.logger = logger
        self.last_route: Optional[Dict] = None
        self.last_slow: Optional[SlowLoopResult] = None
        self._health_packet_lock = threading.Lock()
        self._health_packet_json = ""
        self._health_packet_received = 0.0

    def set_health_event_packet(self, packet: Dict[str, Any]) -> bool:
        """Accept a bounded, structured timeline packet for subsequent health turns."""
        if not isinstance(packet, dict) or not isinstance(packet.get("data"), dict):
            return False
        if not isinstance(packet.get("modalities"), list):
            return False
        serialized = json.dumps(packet, ensure_ascii=False, allow_nan=False)
        if len(serialized) > 4096:
            return False
        with self._health_packet_lock:
            self._health_packet_json = serialized
            self._health_packet_received = time.monotonic()
        return True

    # ---- Fast loop (小脑自主结案) ----

    def fast_loop(
        self,
        user_text: str,
        dispatch_actions: Optional[Callable[[List[Dict]], str]] = None,
    ) -> FastLoopResult:
        result = self.agent.process(user_text)
        intent = result.get("intent", "general_chat")
        actions = result.get("actions") or []
        extra = ""
        if dispatch_actions and actions:
            try:
                extra = dispatch_actions(actions) or ""
            except Exception as e:
                if self.logger:
                    self.logger.warn(f"Cerebellum tool dispatch: {e}")

        # Skin / capture: cerebellum triggers tools; vision node finishes.
        if intent == "skin_check" and (result.get("tts_text") or result.get("response_text")):
            done = FastLoopResult(
                handled=True,
                intent=intent,
                actions=actions,
                response_text=result.get("response_text") or result.get("tts_text") or "",
                tts_text=result.get("tts_text") or result.get("response_text") or "",
                agent_result=result,
                extra_context=extra,
                skip_cerebrum=True,
            )
            self._record_fast_closure(user_text, done)
            return done

        # Tool already produced final speech (reminder / emergency / etc.)
        if result.get("response_text") or result.get("tts_text"):
            done = FastLoopResult(
                handled=True,
                intent=intent,
                actions=actions,
                response_text=result.get("response_text") or result.get("tts_text") or "",
                tts_text=result.get("tts_text") or result.get("response_text") or "",
                agent_result=result,
                extra_context=extra,
                skip_cerebrum=True,
            )
            self._record_fast_closure(user_text, done)
            return done

        return FastLoopResult(
            handled=False,
            intent=intent,
            actions=actions,
            agent_result=result,
            extra_context=extra,
            skip_cerebrum=False,
        )

    def _record_fast_closure(self, user_text: str, fast: FastLoopResult) -> None:
        """Fast-loop tools close on the device and still enter the append-only log.

        The specification's local reminder path must not call a brain, but it
        does record the task before the spoken confirmation is released.
        """
        try:
            self.state_sync.begin_task(
                user_text=user_text,
                intent=fast.intent,
                route={
                    "target": "local",
                    "reason": "fast_loop_local_tool",
                    "privacy_level": "local",
                },
                plan_steps=fast.actions,
            )
            self.state_sync.complete_task(fast.response_text or fast.tts_text or "", "local")
        except Exception as exc:
            if self.logger:
                self.logger.warn(f"fast-loop continuity log failed: {exc}")

    # ---- Slow loop planning ----

    def _build_context(self, user_text: str, fast: FastLoopResult, qos: Dict) -> tuple:
        system_prompt = self.agent.get_system_prompt()
        context = fast.agent_result.get("context_extra") or self.agent._build_context(user_text)
        if fast.extra_context:
            context = f"{fast.extra_context}\n\n{context}" if context else fast.extra_context

        health_query = fast.intent in ("health_report", "vital_signs", "medication", "skin_check") or bool(
            re.search(r"健康|症状|血压|血糖|心率|体征|皮肤|病情|多模态|健康事件", user_text)
        )
        if health_query:
            with self._health_packet_lock:
                packet = (self._health_packet_json if
                          time.monotonic() - self._health_packet_received <= 900 else "")
            if packet:
                context = f"{context}\n\n[近期多模态健康事件]\n{packet}" if context else f"[近期多模态健康事件]\n{packet}"

        rag_sources: List[Dict] = []
        confidence_info = {"confidence": "low", "confidence_score": 0.0}
        if self.kb is not None and qos.get("rag_top_k", 2) > 0:
            include_graph = qos.get("graph_enabled", True)
            rag_context = self.kb.get_context_string(
                user_text, top_k=qos.get("rag_top_k", 2), include_graph=include_graph)
            if rag_context:
                context = (
                    f"{context}\n\n知识库信息：\n{rag_context}"
                    if context else f"知识库信息：\n{rag_context}"
                )
            confidence_info = self.kb.calculate_confidence(user_text, include_graph=include_graph)
            rag_sources = self.kb.get_sources(user_text, include_graph=include_graph)

        full_system = f"{system_prompt}\n\n{context}" if context else system_prompt
        resume = self.state_sync.resume_prompt_suffix()
        if resume:
            full_system = f"{full_system}\n\n{resume}"
        return full_system, context or "", rag_sources, confidence_info

    def decide_route(
        self,
        user_text: str,
        intent: str,
        actions: List[Dict],
        context_text: str,
        qos: Dict,
    ) -> RouteDecision:
        net_q = qos.get("network_quality", "good")
        route = self.router.route(
            user_text=user_text,
            intent=intent,
            actions=actions,
            network_quality=net_q,
            has_media=False,
            context_text=context_text,
        )
        if "[近期多模态健康事件]" in context_text:
            route.target = "local"
            route.reason = "多模态健康事件含设备原始观测，端侧处理"
            route.require_sanitize = False
            route.allow_cloud = False
            route.force_local = True
        if not self.enable_cloud_routing:
            route.target = "local"
            route.reason = "cloud_routing disabled — cerebellum keeps cerebrum local"
            route.require_sanitize = False
        self.last_route = route.to_dict()
        return route

    # ---- Slow loop execution ----

    def slow_loop(
        self,
        user_text: str,
        fast: FastLoopResult,
        *,
        on_tts_chunk: Optional[Callable[[str], None]] = None,
        on_context_ready: Optional[Callable[[List[Dict], Dict[str, Any], Dict[str, Any]], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        network_quality_fn: Optional[Callable[[], str]] = None,
        local_ready_fn: Optional[Callable[[], bool]] = None,
    ) -> SlowLoopResult:
        """点名大脑做推理；失败/弱网时小脑强制切回本地大脑并续接状态。"""
        qos = self.edge.decide()
        full_system, context, rag_sources, confidence_info = self._build_context(
            user_text, fast, qos)

        route = self.decide_route(
            user_text, fast.intent, fast.actions, context, qos)
        if on_context_ready:
            on_context_ready(rag_sources, confidence_info, route.to_dict())
        if self.logger:
            self.logger.info(
                f"Cerebellum route → cerebrum[{route.target}] | {route.reason}")

        # Local QoS tier hint (tiny/small) — does not unload llama-server.
        if hasattr(self.cerebrum.model, "switch_model_tier") and route.target == "local":
            try:
                self.cerebrum.model.switch_model_tier(qos.get("model_tier", "local_small"))
            except Exception:
                pass

        self.state_sync.begin_task(
            user_text=user_text,
            intent=fast.intent,
            route=route.to_dict(),
            context_extra=context,
            plan_steps=fast.agent_result.get("plan_steps") or fast.actions,
        )
        for i, _ in enumerate(fast.actions):
            self.state_sync.mark_step(i, "done")

        history = self.agent.get_history_for_llm(
            max_turns=qos.get("max_history_turns", 4))
        messages = [{"role": "system", "content": full_system}]
        messages.extend(history)
        messages.append({"role": "user", "content": user_text})

        target = route.target
        self.state_sync.advance_saga(SagaPhase.REASONING, detail=target, who="edge")
        handoffs: List[str] = []
        raw_messages = list(messages)

        if target == "cloud" and route.require_sanitize:
            san_msgs, san = self.privacy.sanitize_messages(messages)
            packet = self.state_sync.snapshot_for_cloud(
                sanitized_user=san_msgs[-1]["content"] if san_msgs else user_text,
                sanitized_context=full_system[:2000],
                sanitize_text=lambda text: self.privacy.sanitize(text).text,
            )
            if san_msgs and san_msgs[0].get("role") == "system":
                san_msgs[0]["content"] += "\n\n【端云状态包】\n" + json.dumps(
                    packet, ensure_ascii=False)
            messages = san_msgs
            if self.logger:
                self.logger.info(
                    f"Cerebellum privacy: hits={san.privacy_hits} "
                    f"media_blocked={san.blocked_raw_media}")

        net_q = qos.get("network_quality", "good")
        cascade_candidate = (
            self.cascade_enabled and target == "local" and route.allow_cloud
            and not route.force_local and net_q == "excellent"
        )
        use_stream = self.stream_enabled and bool(qos.get("streaming_mode", False))
        if target == "cloud":
            use_stream = self.stream_enabled and net_q == "excellent"
        guard = getattr(self.agent, "medication_guard", None)
        medication_turn = (
            fast.intent == "medication"
            or bool(re.search(r"药|剂量|服用|停用|停药|mg|毫克", user_text, re.I))
            or bool(guard and any(name.lower() in user_text.lower() for name in guard._drug_index))
        )
        # The confidence gate may shorten speech or prepend a warning. Do not
        # speak raw tokens before that gate has examined the complete answer.
        use_stream = (use_stream and confidence_info.get("confidence") == "high"
                      and float(confidence_info.get("confidence_score", 0) or 0) >= 0.7
                      and not medication_turn and not cascade_candidate)
        # Cloud transport stays incremental for WAL/checkpoint recovery even when
        # confidence or medication safety requires buffering speech until completion.
        stream_backend = use_stream or (target == "cloud" and self.stream_enabled)

        max_tokens = int(qos.get("max_tokens", 512))
        chunk_buffer = {"text": ""}
        punct_marks = set("。！？；\n，、：")
        latency = qos.get("latency_ms", 500)
        flush_threshold = 24 if latency < 500 else 36

        def _flush_stream_token(token: str):
            self.state_sync.append_partial(token)
            if not (use_stream and on_tts_chunk):
                return
            chunk_buffer["text"] += token
            has_punct = any(c in punct_marks for c in token)
            buf = chunk_buffer["text"]
            if has_punct:
                segments = re.split(r"([。！？；\n，、：])", buf)
                for i in range(0, len(segments) - 1, 2):
                    seg = (segments[i] + segments[i + 1]).strip()
                    if seg:
                        on_tts_chunk(strip_markdown(seg))
                chunk_buffer["text"] = segments[-1] if len(segments) % 2 == 1 else ""
            elif len(buf.strip()) >= flush_threshold:
                on_tts_chunk(strip_markdown(buf.strip()))
                chunk_buffer["text"] = ""

        def _net_check():
            if network_quality_fn:
                return network_quality_fn()
            return None

        if target == "local" and local_ready_fn and not local_ready_fn():
            result = CerebrumResult(text="", backend="local", error="local_model_not_ready")
        else:
            result = self.cerebrum.reason(
                messages,
                backend=target,
                stream=stream_backend,
                max_tokens=max_tokens,
                on_token=_flush_stream_token if stream_backend else None,
                cancel_check=cancel_check,
                midstream_net_check=_net_check if target == "cloud" else None,
            )

        if cancel_check and cancel_check():
            return SlowLoopResult(
                text="", tts_text="", display_text="", backend_used=target,
                route=route.to_dict(), qos=qos, confidence=confidence_info,
                rag_sources=rag_sources, error="cancelled")

        if cascade_candidate and result.ok:
            evidence = [str(source.get("content", "")) for source in rag_sources]
            verification = self.cascade_verifier.verify(Answer(
                text=result.text,
                confidence=float(confidence_info.get("confidence_score", 0) or 0),
                evidence=evidence,
            ))
            if not verification.passed:
                self.state_sync.switch_target("cloud", reason="cascade_verification_failed")
                san_msgs, _ = self.privacy.sanitize_messages(raw_messages)
                packet = self.state_sync.snapshot_for_cloud(
                    sanitized_user=san_msgs[-1]["content"] if san_msgs else user_text,
                    sanitized_context=full_system[:2000],
                    sanitize_text=lambda value: self.privacy.sanitize(value).text,
                )
                if san_msgs and san_msgs[0].get("role") == "system":
                    san_msgs[0]["content"] += "\n\n【端云状态包】\n" + json.dumps(packet, ensure_ascii=False)
                cloud_result = self.cerebrum.reason(
                    san_msgs, backend="cloud", stream=False, max_tokens=max_tokens,
                    cancel_check=cancel_check,
                )
                handoffs.append("local→cloud:cascade_verification_failed")
                if cloud_result.ok:
                    result = cloud_result
                    target = "cloud"
                    route.target = "cloud"
                    route.require_sanitize = True
                    route.reason = "级联验证未通过；升级云端"
                    self.last_route = route.to_dict()
                else:
                    self.state_sync.compensate_handoff(cloud_result.error or "cascade_cloud_failed")
                    result = CerebrumResult(text="", backend="local",
                                            error=cloud_result.error or "cascade_cloud_failed")

        # activate failed / cloud error → local cerebrum with state resume
        if (not result.ok) or result.meta.get("need_local_handoff"):
            reason = result.error or "handoff"
            if target == "cloud":
                handoffs.append(f"cloud→local:{reason}")
                if result.text:
                    recorded = self.state_sync.replay_partial_log()
                    if result.text.startswith(recorded):
                        remaining = result.text[len(recorded):]
                        if remaining:
                            self.state_sync.append_partial(remaining, who="cloud")
                self.state_sync.compensate_handoff(reason)
                self.state_sync.write_checkpoint(reason="compensate_resume", backend="local", force=True)
                resume = self.state_sync.resume_prompt_suffix()
                local_msgs = [
                    {"role": "system", "content": full_system + "\n" + resume},
                    *history,
                    {"role": "user", "content": user_text},
                ]
                if local_ready_fn and not local_ready_fn():
                    cont = CerebrumResult(text="", backend="local", error="local_model_not_ready")
                else:
                    cont = self.cerebrum.reason(
                        local_msgs, backend="local", stream=False, max_tokens=max_tokens)
                if cont.text:
                    self.state_sync.append_partial(cont.text, who="edge")
                    if use_stream and on_tts_chunk:
                        chunk_buffer["text"] += cont.text
                merged = ((result.text or "") + (cont.text or "")).strip()
                result = CerebrumResult(
                    text=merged,
                    backend="local",
                    streamed=result.streamed,
                    handoff_from="cloud",
                    error=None if cont.ok else (cont.error or "local_resume_empty"),
                )
                target = "local"
            elif not result.ok:
                self.state_sync.fail_task(result.error or "cerebrum_failed")
                self.cerebrum.prefer_local()
                fallback = "本地推理暂不可用，请稍后再试。"
                if on_tts_chunk:
                    on_tts_chunk(fallback)
                return SlowLoopResult(
                    text="",
                    tts_text=fallback,
                    display_text=fallback,
                    backend_used="local",
                    route=route.to_dict(),
                    qos=qos,
                    confidence=confidence_info,
                    rag_sources=rag_sources,
                    handoffs=handoffs,
                    error=result.error,
                )

        if use_stream and on_tts_chunk and chunk_buffer["text"].strip():
            on_tts_chunk(strip_markdown(chunk_buffer["text"].strip()))
            chunk_buffer["text"] = ""

        # Cloud turn done → merge optional delta ack, warm local cerebrum
        if route.target == "cloud":
            if result.text:
                self._try_merge_cloud_delta(result.text)
            self.cerebrum.prefer_local()

        text = result.text or ""
        if hasattr(self.cerebrum.model, "_strip_thinking_trace") and text:
            text = self.cerebrum.model._strip_thinking_trace(text) or text
        # Strip trailing machine delta block from user-facing text if present
        text = self._strip_delta_trailer(text)

        safety_gated = medication_turn and medication_advice_requires_review(text)
        if safety_gated:
            text = "我不能确认具体的用药调整或剂量。请核对药品说明书，并咨询医生或药师。"

        tts_g, display, meta = apply_confidence_gate(
            text, confidence_info, rag_sources, self.language)

        speech_detail = ""
        if not use_stream:
            tts_g, speech_detail = split_spoken_detail(text, tts_g, confidence_info)

        if not use_stream and on_tts_chunk and tts_g:
            for speech_chunk in split_tts_sentences(tts_g):
                on_tts_chunk(speech_chunk)

        if text and not result.error:
            self.agent.record_turn(user_text, text)
            self.state_sync.complete_task(text, target)
        else:
            self.state_sync.fail_task(result.error or "empty_response")

        out = SlowLoopResult(
            text=text,
            tts_text=tts_g or text,
            display_text=display or text,
            backend_used=target,
            route=route.to_dict(),
            qos=qos,
            confidence=confidence_info,
            rag_sources=rag_sources,
            gated=bool(meta.get("gated")) or safety_gated,
            handoffs=handoffs,
            streamed=bool(result.streamed and use_stream and on_tts_chunk),
            speech_detail=speech_detail,
            error=result.error,
        )
        self.last_slow = out
        return out

    _DELTA_TRAILER_RE = re.compile(
        r"\n?```json\s*(\{[\s\S]*?\"delta\"[\s\S]*?\})\s*```\s*$"
        r"|\n?(\{\s*\"delta\"\s*:\s*\{[\s\S]*\}\s*\})\s*$",
        re.MULTILINE,
    )

    def _try_merge_cloud_delta(self, cloud_text: str):
        """If cloud appended a small delta JSON, merge into edge WAL/vector."""
        try:
            m = self._DELTA_TRAILER_RE.search(cloud_text or "")
            if not m:
                return
            raw = m.group(1) or m.group(2)
            data = json.loads(raw)
            info = self.state_sync.merge_remote_delta(data)
            if self.logger and info.get("merged"):
                self.logger.info(f"Cerebellum merged cloud delta: {info}")
        except Exception as e:
            if self.logger:
                self.logger.warn(f"cloud delta merge skipped: {e}")

    @staticmethod
    def _strip_delta_trailer(text: str) -> str:
        if not text:
            return text
        return Cerebellum._DELTA_TRAILER_RE.sub("", text).rstrip()

    def architecture_status(self, qos: Optional[Dict] = None) -> Dict[str, Any]:
        qos = qos or self.edge.decide()
        sync = self.state_sync.get_public_status()
        return {
            "architecture": self.ARCHITECTURE,
            "cerebellum": {
                "role": "edge_agent_runtime",
                "fast_loop": "intent_tools_privacy_route_state",
                "slow_loop": "cerebrum_dispatch",
            },
            "cerebrum": {
                "active": self.cerebrum.active_backend,
                "backends": ["local", "cloud"],
            },
            "last_route": self.last_route,
            "last_slow": self.last_slow.to_status() if self.last_slow else None,
            "qos": {
                "network_quality": qos.get("network_quality"),
                "force_local_runtime": qos.get("force_local_runtime"),
                "resource_level": qos.get("resource_level"),
                "memory_available_mb": qos.get("memory_available_mb"),
            },
            "state_sync": sync,
        }
