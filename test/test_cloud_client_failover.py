"""Cloud request failures must return promptly to the edge handoff path."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.large_model_interface import ModelInterface
from utils.cerebrum import DualCerebrum
from utils.cerebellum import Cerebellum, FastLoopResult
from utils.agent_core import AgentCore
from utils.dynamic_router import DynamicRouter
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.privacy_barrier import PrivacyBarrier


class CloudClientFailoverTests(unittest.TestCase):
    def setUp(self):
        self.model = ModelInterface.__new__(ModelInterface)
        self.model.llama = None
        self.model.llm_mode = "online"
        self.model.online_model = "deepseek-chat"
        self.model.logger = None
        self.model.client = Mock()
        self.model.client.chat.completions.create.side_effect = ConnectionError("offline")
        self.messages = [{"role": "user", "content": "test"}]

    def test_non_streaming_failure_has_one_attempt(self):
        self.assertIsNone(self.model.chat_completion(self.messages))
        self.assertEqual(self.model.client.chat.completions.create.call_count, 1)

    def test_streaming_failure_has_one_attempt(self):
        with self.assertRaises(ConnectionError):
            list(self.model.chat_completion_stream(self.messages))
        self.assertEqual(self.model.client.chat.completions.create.call_count, 1)

    def test_local_stream_failure_is_reported_to_cerebrum(self):
        self.model.llm_mode = "offline"
        self.model.offline_platform = "llama_server"
        self.model.offline_model = "local-test"
        self.model.thinking_enabled = False
        self.model.switch_execution_target = Mock(return_value=True)
        result = DualCerebrum(self.model).reason(
            self.messages, backend="local", stream=True, on_token=lambda _: None)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "offline")
        self.assertEqual(self.model.client.chat.completions.create.call_count, 1)

    def test_partial_stream_failure_preserves_text_and_requests_handoff(self):
        def interrupted(*args, **kwargs):
            yield "已收到的片段。"
            raise ConnectionError("stream interrupted")

        self.model.switch_execution_target = Mock(return_value=True)
        self.model.chat_completion_stream = interrupted
        tokens = []
        result = DualCerebrum(self.model).reason(
            self.messages, backend="cloud", stream=True, on_token=tokens.append)
        self.assertEqual(result.text, "已收到的片段。")
        self.assertEqual(tokens, [result.text])
        self.assertFalse(result.ok)
        self.assertTrue(result.meta["need_local_handoff"])

    def test_cerebellum_completes_local_resume_after_partial_cloud_failure(self):
        class InterruptedModel:
            def switch_execution_target(self, target):
                self.target = target
                return True

            def chat_completion_stream(self, messages, max_tokens=512):
                yield "云端片段。"
                raise ConnectionError("stream interrupted")

            def chat_completion(self, messages, max_tokens=512):
                return "本地续接。"

        class FixedEdge:
            def decide(self):
                return {"network_quality": "excellent", "streaming_mode": True,
                        "max_tokens": 32, "rag_top_k": 1}

        class HighConfidenceKB:
            def get_context_string(self, *args, **kwargs):
                return ""

            def calculate_confidence(self, *args, **kwargs):
                return {"confidence": "high", "confidence_score": 0.9}

            def get_sources(self, *args, **kwargs):
                return []

        with tempfile.TemporaryDirectory() as root:
            agent = AgentCore(logger=None)
            privacy = PrivacyBarrier()
            sync = EdgeCloudStateSync(root)
            runtime = Cerebellum(
                agent_core=agent, cerebrum=DualCerebrum(InterruptedModel()),
                router=DynamicRouter(privacy), privacy=privacy, state_sync=sync,
                edge_controller=FixedEdge(), knowledge_base=HighConfidenceKB(),
                stream_enabled=True,
            )
            fast = FastLoopResult(
                handled=False, intent="health_report", actions=[],
                agent_result={"context_extra": "", "plan_steps": []},
            )
            chunks = []
            result = runtime.slow_loop(
                "请综合近一个月血糖记录写趋势总结并对比饮食影响",
                fast, on_tts_chunk=chunks.append,
            )
            self.assertEqual(result.route["target"], "cloud")
            self.assertEqual(result.backend_used, "local")
            self.assertIsNone(result.error)
            self.assertEqual(result.text, "云端片段。本地续接。")
            self.assertIn("本地续接", "".join(chunks))
            self.assertTrue(result.handoffs)

    def test_partial_cloud_text_does_not_complete_failed_local_resume(self):
        class BothBackendsFail:
            def switch_execution_target(self, target):
                return True

            def chat_completion_stream(self, messages, max_tokens=512):
                yield "云端片段。"
                raise ConnectionError("stream interrupted")

            def chat_completion(self, messages, max_tokens=512):
                return None

        class FixedEdge:
            def decide(self):
                return {"network_quality": "excellent", "streaming_mode": True,
                        "max_tokens": 32, "rag_top_k": 1}

        class HighConfidenceKB:
            def get_context_string(self, *args, **kwargs):
                return ""

            def calculate_confidence(self, *args, **kwargs):
                return {"confidence": "high", "confidence_score": 0.9}

            def get_sources(self, *args, **kwargs):
                return []

        with tempfile.TemporaryDirectory() as root:
            agent = AgentCore(logger=None)
            privacy = PrivacyBarrier()
            sync = EdgeCloudStateSync(root)
            runtime = Cerebellum(
                agent_core=agent, cerebrum=DualCerebrum(BothBackendsFail()),
                router=DynamicRouter(privacy), privacy=privacy, state_sync=sync,
                edge_controller=FixedEdge(), knowledge_base=HighConfidenceKB(),
                stream_enabled=True,
            )
            fast = FastLoopResult(
                handled=False, intent="health_report", actions=[],
                agent_result={"context_extra": "", "plan_steps": []},
            )
            result = runtime.slow_loop(
                "请综合近一个月血糖记录写趋势总结并对比饮食影响",
                fast, on_tts_chunk=lambda _: None)
            self.assertEqual(result.text, "云端片段。")
            self.assertEqual(result.error, "local_resume_empty")
            self.assertEqual(sync.get_public_status()["task_status"], "failed")

    def test_low_confidence_answer_waits_for_speech_gate(self):
        class Model:
            streamed = False

            def switch_execution_target(self, target):
                return True

            def chat_completion_stream(self, messages, max_tokens=512):
                self.streamed = True
                yield "part one. "
                yield "part two."

            def chat_completion(self, messages, max_tokens=512):
                return "第一句。第二句。第三句。"

        class Edge:
            def decide(self):
                return {"network_quality": "excellent", "streaming_mode": True,
                        "max_tokens": 32, "rag_top_k": 0}

        with tempfile.TemporaryDirectory() as root:
            agent = AgentCore(logger=None)
            privacy = PrivacyBarrier()
            model = Model()
            sync = EdgeCloudStateSync(root)
            runtime = Cerebellum(
                agent_core=agent, cerebrum=DualCerebrum(model),
                router=DynamicRouter(privacy), privacy=privacy,
                state_sync=sync, edge_controller=Edge(),
                stream_enabled=True,
            )
            fast = FastLoopResult(
                handled=False, intent="health_report", actions=[],
                agent_result={"context_extra": "", "plan_steps": []},
            )
            chunks = []
            result = runtime.slow_loop(
                "请综合近一个月血糖记录写趋势总结并对比饮食影响",
                fast, on_tts_chunk=chunks.append,
            )
            self.assertFalse(result.streamed)
            self.assertTrue(model.streamed)
            self.assertTrue(result.gated)
            self.assertEqual("".join(chunks), result.tts_text)
            self.assertGreaterEqual(len(chunks), 2)
            self.assertEqual(sync.get_public_status()["conversation_turns"], 1)
            self.assertTrue(chunks[0].startswith("以下内容仅供参考"))

    def test_high_confidence_stream_keeps_sentence_punctuation(self):
        class Model:
            def switch_execution_target(self, target):
                return True

            def chat_completion_stream(self, messages, max_tokens=512):
                yield "你好。"
                yield "请记录症状。"

        class Edge:
            def decide(self):
                return {"network_quality": "excellent", "streaming_mode": True,
                        "max_tokens": 32, "rag_top_k": 1}

        class KB:
            def get_context_string(self, *args, **kwargs):
                return ""

            def calculate_confidence(self, *args, **kwargs):
                return {"confidence": "high", "confidence_score": 0.9}

            def get_sources(self, *args, **kwargs):
                return []

        with tempfile.TemporaryDirectory() as root:
            agent = AgentCore(logger=None)
            privacy = PrivacyBarrier()
            runtime = Cerebellum(
                agent_core=agent, cerebrum=DualCerebrum(Model()),
                router=DynamicRouter(privacy), privacy=privacy,
                state_sync=EdgeCloudStateSync(root), edge_controller=Edge(),
                knowledge_base=KB(), stream_enabled=True,
            )
            fast = FastLoopResult(
                handled=False, intent="health_report", actions=[],
                agent_result={"context_extra": "", "plan_steps": []},
            )
            chunks = []
            result = runtime.slow_loop(
                "请综合近一个月血糖记录写趋势总结并对比饮食影响",
                fast, on_tts_chunk=chunks.append,
            )
            self.assertTrue(result.streamed)
            self.assertEqual(chunks, ["你好。", "请记录症状。"])

    def test_cloud_client_has_bounded_connect_and_no_sdk_retries(self):
        self.model.online_base_url = "https://api.deepseek.com/v1"
        self.model.online_api_key = "test-only"
        self.model.online_platform = "deepseek"
        with patch("utils.large_model_interface.OpenAI") as client_class:
            self.assertTrue(self.model.switch_execution_target("cloud"))
        kwargs = client_class.call_args.kwargs
        self.assertEqual(kwargs["max_retries"], 0)
        self.assertEqual(kwargs["timeout"].connect, 5.0)


if __name__ == "__main__":
    unittest.main()
