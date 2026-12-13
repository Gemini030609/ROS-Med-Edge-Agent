"""One streamed answer must have one end marker after all spoken text."""

import threading
from types import SimpleNamespace
import unittest

from med_agent.agent_node import AgentNode


class Publisher:
    def __init__(self):
        self.messages = []

    def publish(self, message):
        self.messages.append(message.data)


class AgentStreamEndTests(unittest.TestCase):
    def test_cancel_without_active_stream_emits_no_end_marker(self):
        speech = Publisher()
        fake = SimpleNamespace(
            _stream_cancelled=threading.Event(),
            _stream_thread=None,
            _sentence_pub=speech,
        )
        AgentNode._cancel_stream(fake)
        self.assertEqual(speech.messages, [])
        self.assertTrue(fake._stream_cancelled.is_set())

    def test_active_stream_cancel_emits_one_end_marker(self):
        speech = Publisher()
        fake = SimpleNamespace(
            _stream_cancelled=threading.Event(),
            _stream_thread=SimpleNamespace(is_alive=lambda: True),
            _sentence_pub=speech,
        )
        AgentNode._cancel_stream(fake)
        AgentNode._cancel_stream(fake)
        self.assertEqual(speech.messages, ["__STREAM_END__"])

    def test_low_confidence_disclaimer_precedes_single_end(self):
        speech = Publisher()
        display = Publisher()
        done = Publisher()
        slow = SimpleNamespace(
            gated=True, confidence={"confidence": "low", "confidence_score": 0.3},
            streamed=True, display_text="最终显示文本", route={"target": "local"},
            backend_used="local", handoffs=[], rag_sources=[], qos={},
            speech_detail="",
        )

        def slow_loop(*args, **kwargs):
            kwargs["on_context_ready"](
                [{"type": "vector", "content": "证据"}],
                {"confidence": "low", "confidence_score": 0.3},
                {"target": "local"})
            kwargs["on_tts_chunk"]("第一句。")
            kwargs["on_tts_chunk"]("第二句。")
            return slow

        sources = Publisher()
        fake = SimpleNamespace(
            cerebellum=SimpleNamespace(slow_loop=slow_loop),
            _stream_cancelled=threading.Event(),
            network_monitor=SimpleNamespace(get_network_quality=lambda: "good"),
            _sentence_pub=speech, _text_pub=display, _task_done_pub=done,
            _route_pub=Publisher(), _sources_pub=sources,
            _speech_detail_pub=Publisher(),
            state_sync=SimpleNamespace(get_public_status=lambda: {}),
            telemetry=SimpleNamespace(emit=lambda *args, **kwargs: None),
            _set_phase=lambda *args, **kwargs: None,
            _publish_status=lambda: None,
        )
        AgentNode._run_slow_loop(fake, "问题", SimpleNamespace())
        self.assertEqual(speech.messages, [
            "第一句。", "第二句。", "以下内容仅供参考，不能替代专业医疗意见。",
            "__STREAM_END__",
        ])
        self.assertEqual(display.messages, ["最终显示文本"])
        self.assertEqual(done.messages, ["done"])
        self.assertEqual(
            [__import__("json").loads(message)["phase"] for message in sources.messages],
            ["retrieved", "complete"])


if __name__ == "__main__":
    unittest.main()
