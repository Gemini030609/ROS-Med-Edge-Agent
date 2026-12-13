"""Exercise the sanitized cloud packet and return delta through the slow loop."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))
from utils.cerebellum import Cerebellum, FastLoopResult
from utils.cerebrum import CerebrumResult
from utils.dynamic_router import RouteDecision
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.privacy_barrier import PrivacyBarrier


class TrackingState(EdgeCloudStateSync):
    def begin_task(self, *args, **kwargs):
        task_id = super().begin_task(*args, **kwargs)
        self.append_partial("我叫张三，手机号13812345678", who="cloud")
        return task_id

    def merge_remote_delta(self, delta):
        self.merge_result = super().merge_remote_delta(delta)
        return self.merge_result

    def complete_task(self, response_text, target):
        self.completed_partial = self.replay_partial_log()
        super().complete_task(response_text, target)


class FakeAgent:
    def get_system_prompt(self):
        return "请回答问题"

    def _build_context(self, user_text):
        return ""

    def get_history_for_llm(self, max_turns=4):
        return []

    def record_turn(self, user_text, answer):
        self.last_answer = answer


class FakeEdge:
    def decide(self):
        return {"network_quality": "excellent", "graph_enabled": False,
                "max_tokens": 128, "latency_ms": 100}


class FakeRouter:
    def route(self, **kwargs):
        return RouteDecision(
            target="cloud", reason="test", complexity="complex", complexity_score=0.9,
            privacy_level="medium", network_quality="excellent", require_sanitize=True,
            allow_cloud=True, force_local=False,
        )


class FakeCerebrum:
    model = None

    def reason(self, messages, *, backend, **kwargs):
        assert backend == "cloud"
        packet = json.loads(messages[0]["content"].split("【端云状态包】\n", 1)[1])
        assert "张三" not in json.dumps(packet, ensure_ascii=False)
        assert "13812345678" not in json.dumps(packet, ensure_ascii=False)
        continuation = "，请复测。"
        vector = dict(packet["vector"])
        vector["cloud"] += 1
        delta = {"delta": {
            "task_id": packet["task_id"],
            "projection_id": packet["projection_id"],
            "continuation": continuation,
            "continuation_hash": hashlib.sha256(continuation.encode()).hexdigest()[:16],
            "vector": vector,
        }}
        return CerebrumResult(
            text="新增文本\n```json\n" + json.dumps(delta, ensure_ascii=False) + "\n```",
            backend="cloud",
        )

    def prefer_local(self):
        pass


class CerebellumProjectionFlowTest(unittest.TestCase):
    def test_slow_loop_sends_sanitized_packet_and_merges_continuation(self):
        with tempfile.TemporaryDirectory() as temp:
            state = TrackingState(temp)
            agent = FakeAgent()
            loop = Cerebellum(
                agent_core=agent, cerebrum=FakeCerebrum(), router=FakeRouter(),
                privacy=PrivacyBarrier(), state_sync=state, edge_controller=FakeEdge(),
                stream_enabled=False,
            )
            fast = FastLoopResult(handled=False, intent="health_report", agent_result={})
            result = loop.slow_loop("请总结最近记录", fast)
            self.assertEqual(result.backend_used, "cloud")
            self.assertEqual(state.merge_result["reason"], "projection_continuation")
            self.assertEqual(state.completed_partial, "我叫张三，手机号13812345678，请复测。")
            self.assertEqual(agent.last_answer, "新增文本")


if __name__ == "__main__":
    unittest.main()
