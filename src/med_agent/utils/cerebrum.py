"""Cerebrum — reasoning backends for the edge medical Agent.

大脑 = 可切换的推理后端（端侧本地 LLM / 云端 LLM），不负责任务编排。
小脑通过 DualCerebrum 点名调用，用完默认切回本地以稳住 Orin 显存。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional


CancelCheck = Callable[[], bool]
TokenCallback = Callable[[str], None]


@dataclass
class CerebrumResult:
    text: str
    backend: str  # local | cloud
    streamed: bool = False
    error: Optional[str] = None
    handoff_from: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return bool(self.text) and not self.error


class DualCerebrum:
    """Thin facade over ModelInterface as local/cloud reasoning backends.

    - local: llama-server / in-process GGUF on device
    - cloud: OpenAI-compatible remote API
    """

    def __init__(self, model_client, logger=None):
        self.model = model_client
        self.logger = logger
        self._active = "local"

    @property
    def active_backend(self) -> str:
        return self._active

    def available(self, backend: str = "local") -> bool:
        if self.model is None:
            return False
        if backend == "cloud":
            # Soft check: can switch client; real failure handled at call time.
            return True
        return True

    def activate(self, backend: str) -> bool:
        backend = (backend or "local").lower()
        if backend not in ("local", "cloud"):
            backend = "local"
        if self.model is None:
            return False
        ok = True
        if hasattr(self.model, "switch_execution_target"):
            ok = bool(self.model.switch_execution_target(backend))
        else:
            # Legacy: map to llm_mode
            if backend == "cloud":
                self.model.llm_mode = "online"
            else:
                self.model.llm_mode = "offline"
        if ok:
            self._active = backend
            if self.logger:
                self.logger.info(f"Cerebrum active → {backend}")
        return ok

    def prefer_local(self):
        """Keep edge warm: after cloud turns, return to local backend."""
        try:
            self.activate("local")
        except Exception:
            pass

    def reason(
        self,
        messages: List[Dict],
        *,
        backend: str = "local",
        stream: bool = False,
        max_tokens: int = 512,
        on_token: Optional[TokenCallback] = None,
        cancel_check: Optional[CancelCheck] = None,
        midstream_net_check: Optional[Callable[[], Optional[str]]] = None,
    ) -> CerebrumResult:
        """Run one reasoning pass on the selected backend.

        midstream_net_check: optional; if returns 'weak'|'offline' during cloud
        stream, abort so cerebellum can handoff to local.
        """
        if self.model is None:
            return CerebrumResult(text="", backend=backend, error="cerebrum_unavailable")

        if not self.activate(backend):
            return CerebrumResult(text="", backend=backend, error="activate_failed")

        full = ""
        exposed_stream = stream and on_token is not None
        streaming = (exposed_stream or cancel_check is not None) and hasattr(
            self.model, "chat_completion_stream")
        token_stream = None
        try:
            if streaming:
                token_stream = self.model.chat_completion_stream(messages, max_tokens=max_tokens)
                for token in token_stream:
                    if cancel_check and cancel_check():
                        return CerebrumResult(
                            text=full, backend=backend, streamed=exposed_stream, error="cancelled")
                    if backend == "cloud" and midstream_net_check:
                        nq = midstream_net_check()
                        if nq in ("weak", "offline"):
                            return CerebrumResult(
                                text=full,
                                backend=backend,
                                streamed=True,
                                error=f"midstream_{nq}",
                                meta={"need_local_handoff": True, "network_quality": nq},
                            )
                    full += token
                    if on_token is not None and exposed_stream:
                        on_token(token)
                return CerebrumResult(text=full, backend=backend, streamed=exposed_stream)

            text = self.model.chat_completion(messages, max_tokens=max_tokens) or ""
            if hasattr(self.model, "_strip_thinking_trace") and text:
                text = self.model._strip_thinking_trace(text) or text
            return CerebrumResult(text=text, backend=backend, streamed=False)
        except Exception as e:
            if self.logger:
                self.logger.error(f"Cerebrum[{backend}] error: {e}")
            return CerebrumResult(
                text=full, backend=backend, streamed=exposed_stream, error=str(e),
                meta={"need_local_handoff": True} if backend == "cloud" else {},
            )
        finally:
            if token_stream is not None and hasattr(token_stream, "close"):
                token_stream.close()
