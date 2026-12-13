"""The ROS Agent slow-loop owner can upgrade a rejected local answer."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.cerebellum import Cerebellum, FastLoopResult
from utils.cerebrum import CerebrumResult
from utils.dynamic_router import RouteDecision
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.privacy_barrier import PrivacyBarrier


class Agent:
    def get_system_prompt(self):
        return "依据证据回答"

    def _build_context(self, user_text):
        return ""

    def get_history_for_llm(self, max_turns=4):
        return []

    def record_turn(self, user_text, answer):
        self.answer = answer


class Edge:
    def decide(self):
        return {"network_quality": "excellent", "streaming_mode": True,
                "max_tokens": 96, "latency_ms": 100, "rag_top_k": 0}


class Router:
    def route(self, **kwargs):
        return RouteDecision(target="local", reason="simple", complexity="simple",
                             complexity_score=0.1, privacy_level="low",
                             network_quality="excellent", require_sanitize=False,
                             allow_cloud=True, force_local=False)


class Model:
    def __init__(self, local_text, cloud_text="请咨询医生或药师。"):
        self.model = self
        self.local_text = local_text
        self.cloud_text = cloud_text
        self.calls = []

    def reason(self, messages, *, backend, stream, **kwargs):
        self.calls.append((backend, stream, messages))
        text = self.local_text if backend == "local" else self.cloud_text
        return CerebrumResult(text=text, backend=backend,
                              error="cloud_unavailable" if backend == "cloud" and not text else None)

    def prefer_local(self):
        pass


class CascadeRuntimeTests(unittest.TestCase):
    def run_loop(self, model):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state = EdgeCloudStateSync(temp.name)
        agent = Agent()
        loop = Cerebellum(agent, model, Router(), PrivacyBarrier(), state, Edge(),
                          stream_enabled=True, cascade_enabled=True)
        loop._build_context = lambda *args: (
            "依据证据回答", "", [], {"confidence": "high", "confidence_score": 0.9}
        )
        spoken = []
        result = loop.slow_loop("请说明日常用药注意事项", FastLoopResult(
            handled=False, intent="general_chat"), on_tts_chunk=spoken.append)
        return state, agent, result, spoken

    def test_rejected_local_answer_escalates_with_one_task(self):
        model = Model("建议停药。")
        state, agent, result, spoken = self.run_loop(model)
        self.assertEqual([call[:2] for call in model.calls],
                         [("local", False), ("cloud", False)])
        self.assertIn("【端云状态包】", model.calls[1][2][0]["content"])
        self.assertEqual(result.backend_used, "cloud")
        self.assertEqual(result.route["target"], "cloud")
        self.assertEqual(result.handoffs, ["local→cloud:cascade_verification_failed"])
        self.assertNotIn("建议停药", "".join(spoken))
        self.assertEqual(agent.answer, "请咨询医生或药师。")
        self.assertIsNone(state._state["active_task"])

    def test_verified_local_answer_avoids_cloud(self):
        model = Model("用药应遵医嘱，并核对说明书。")
        _, _, result, spoken = self.run_loop(model)
        self.assertEqual([call[0] for call in model.calls], ["local"])
        self.assertEqual(result.backend_used, "local")
        self.assertEqual(spoken, ["用药应遵医嘱，并核对说明书。"])

    def test_cloud_failure_does_not_publish_rejected_local_answer(self):
        model = Model("建议停药。", cloud_text="")
        state, _, result, spoken = self.run_loop(model)
        self.assertEqual(result.error, "cloud_unavailable")
        self.assertNotIn("建议停药", "".join(spoken))
        self.assertEqual(spoken, ["本地推理暂不可用，请稍后再试。"])
        self.assertIsNone(state._state["lease"])


if __name__ == "__main__":
    unittest.main()
