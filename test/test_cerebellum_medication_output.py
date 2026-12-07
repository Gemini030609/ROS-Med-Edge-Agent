"""Medication model output is checked before any streaming speech."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.cerebellum import Cerebellum, FastLoopResult, split_tts_sentences
from utils.cerebrum import CerebrumResult
from utils.dynamic_router import RouteDecision
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.medication_safety_guard import MedicationSafetyGuard, medication_advice_requires_review
from utils.privacy_barrier import PrivacyBarrier


class Agent:
    def __init__(self, guard):
        self.medication_guard = guard
        self.last_answer = None

    def get_system_prompt(self):
        return "回答用药问题"

    def _build_context(self, user_text):
        return ""

    def get_history_for_llm(self, max_turns=4):
        return []

    def record_turn(self, user_text, answer):
        self.last_answer = answer


class Edge:
    def decide(self):
        return {"network_quality": "excellent", "streaming_mode": True,
                "max_tokens": 128, "latency_ms": 100, "rag_top_k": 0}


class Router:
    def route(self, **kwargs):
        return RouteDecision(target="local", reason="test", complexity="simple",
                             complexity_score=0.1, privacy_level="low",
                             network_quality="excellent", require_sanitize=False,
                             allow_cloud=True, force_local=False)


class Model:
    def __init__(self):
        self.model = self
        self.stream_requested = None

    def reason(self, messages, *, backend, stream, **kwargs):
        self.stream_requested = stream
        return CerebrumResult(text="布洛芬每天服用800mg。", backend="local")


class MedicationOutputTests(unittest.TestCase):
    def test_sentence_split_keeps_order(self):
        text = "第一句。第二句，后续。"
        self.assertEqual("".join(split_tts_sentences(text)), text)
        self.assertGreaterEqual(len(split_tts_sentences(text)), 2)

    def test_direct_adjustment_detection_preserves_negation(self):
        self.assertTrue(medication_advice_requires_review("建议停药。"))
        self.assertFalse(medication_advice_requires_review("不建议停药，请咨询医生。"))
        self.assertTrue(medication_advice_requires_review("每天服用两片。"))
        self.assertTrue(medication_advice_requires_review("建议布洛芬800mg，每日三次。"))

    def test_medication_question_waits_and_replaces_direct_dose(self):
        with tempfile.TemporaryDirectory() as temp:
            guard = MedicationSafetyGuard(audit_log_path=str(Path(temp) / "audit.jsonl"))
            agent = Agent(guard)
            model = Model()
            loop = Cerebellum(agent, model, Router(), PrivacyBarrier(),
                              EdgeCloudStateSync(temp), Edge(), stream_enabled=True)
            loop._build_context = lambda *args: (
                "回答用药问题", "", [], {"confidence": "high", "confidence_score": 0.9}
            )
            chunks = []
            result = loop.slow_loop(
                "布洛芬能吃吗？", FastLoopResult(handled=False, intent="general_chat"),
                on_tts_chunk=chunks.append,
            )
            self.assertFalse(model.stream_requested)
            self.assertNotIn("800mg", "".join(chunks))
            self.assertIn("咨询医生或药师", result.display_text)
            self.assertEqual("".join(chunks), result.tts_text)
            self.assertEqual(agent.last_answer, result.text)
            self.assertTrue(result.gated)


if __name__ == "__main__":
    unittest.main()
