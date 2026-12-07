"""Cloud transport checkpoints survive interrupted low-confidence turns."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.agent_core import AgentCore
from utils.cerebellum import Cerebellum, FastLoopResult
from utils.cerebrum import DualCerebrum
from utils.dynamic_router import RouteDecision
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.privacy_barrier import PrivacyBarrier


class CloudRouter:
    def route(self, **kwargs):
        return RouteDecision(target="cloud", reason="test", complexity="complex",
                             complexity_score=0.8, privacy_level="medium",
                             network_quality="excellent", require_sanitize=True,
                             allow_cloud=True, force_local=False)


class Edge:
    def decide(self):
        return {"network_quality": "excellent", "streaming_mode": True,
                "max_tokens": 32, "rag_top_k": 0}


class InterruptedModel:
    def switch_execution_target(self, target):
        self.target = target
        return True

    def chat_completion_stream(self, messages, max_tokens=512):
        yield "Cloud prefix. "
        raise ConnectionError("connection dropped")

    def chat_completion(self, messages, max_tokens=512):
        if self.target != "offline" and self.target != "local":
            raise AssertionError("local continuation was not selected")
        return "Local continuation."


class CloudTransportCheckpointTests(unittest.TestCase):
    def test_interruption_buffers_speech_and_resumes_from_recorded_prefix(self):
        with tempfile.TemporaryDirectory() as root:
            agent = AgentCore(logger=None)
            privacy = PrivacyBarrier()
            sync = EdgeCloudStateSync(root)
            recorded_before_completion = []
            complete_task = sync.complete_task

            def record_checkpoint(response_text, target):
                recorded_before_completion.append(sync.replay_partial_log())
                complete_task(response_text, target)

            sync.complete_task = record_checkpoint
            runtime = Cerebellum(
                agent_core=agent, cerebrum=DualCerebrum(InterruptedModel()),
                router=CloudRouter(), privacy=privacy, state_sync=sync,
                edge_controller=Edge(), stream_enabled=True,
            )
            fast = FastLoopResult(handled=False, intent="health_report", actions=[],
                                  agent_result={"context_extra": "", "plan_steps": []})
            speech = []
            result = runtime.slow_loop(
                "Summarize my glucose trend for the last month.", fast,
                on_tts_chunk=speech.append)
            self.assertEqual(result.backend_used, "local")
            self.assertEqual(result.text, "Cloud prefix. Local continuation.")
            self.assertEqual("".join(speech), result.tts_text)
            self.assertGreaterEqual(len(speech), 2)
            self.assertFalse(result.streamed)
            self.assertEqual(sync.get_public_status()["conversation_turns"], 1)
            self.assertEqual(recorded_before_completion, [result.text])
            self.assertTrue(result.handoffs)


if __name__ == "__main__":
    unittest.main()
