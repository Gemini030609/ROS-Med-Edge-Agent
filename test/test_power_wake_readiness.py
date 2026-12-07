"""Model cold start readiness is checked before resumed local reasoning."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.agent_core import AgentCore
from utils.cerebellum import Cerebellum, FastLoopResult
from utils.cerebrum import CerebrumResult
from utils.dynamic_router import RouteDecision
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.power_policy import LlamaServerManager, PowerPolicy
from utils.privacy_barrier import PrivacyBarrier


class HealthHandler(BaseHTTPRequestHandler):
    calls = 0

    def do_GET(self):
        type(self).calls += 1
        self.send_response(503 if self.calls < 3 else 200)
        self.end_headers()

    def log_message(self, *args):
        pass


class LocalRouter:
    def route(self, **kwargs):
        return RouteDecision(target="local", reason="test", complexity="simple",
                             complexity_score=0.1, privacy_level="low",
                             network_quality="excellent", require_sanitize=False,
                             allow_cloud=False, force_local=True)


class Edge:
    def decide(self):
        return {"network_quality": "excellent", "streaming_mode": False,
                "max_tokens": 32, "rag_top_k": 0}


class Model:
    def __init__(self):
        self.model = self
        self.calls = 0

    def reason(self, messages, *, backend, **kwargs):
        self.calls += 1
        return CerebrumResult(text="Ready response.", backend=backend)

    def prefer_local(self):
        pass


class PowerWakeReadinessTests(unittest.TestCase):
    def test_waits_for_health_success(self):
        HealthHandler.calls = 0
        server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            manager = LlamaServerManager(port=server.server_port)
            self.assertTrue(manager.wait_until_ready(timeout_sec=2))
            self.assertGreaterEqual(HealthHandler.calls, 3)
        finally:
            server.shutdown()
            server.server_close()

    def test_local_reason_waits_and_reports_unready_without_model_call(self):
        for ready in (False, True):
            with self.subTest(ready=ready), tempfile.TemporaryDirectory() as root:
                model = Model()
                runtime = Cerebellum(
                    agent_core=AgentCore(logger=None), cerebrum=model,
                    router=LocalRouter(), privacy=PrivacyBarrier(),
                    state_sync=EdgeCloudStateSync(root), edge_controller=Edge(),
                    stream_enabled=False,
                )
                fast = FastLoopResult(handled=False, intent="general_chat", actions=[],
                                      agent_result={"context_extra": "", "plan_steps": []})
                checks = []
                result = runtime.slow_loop(
                    "Summarize the record.", fast,
                    local_ready_fn=lambda: checks.append("health") or ready)
                self.assertEqual(checks, ["health"])
                self.assertEqual(model.calls, int(ready))
                self.assertEqual(result.text, "Ready response." if ready else "")

    def test_wake_exposes_cold_start_signal(self):
        class FakeLlama:
            def stop(self):
                return True

            def start_async(self):
                return True

        policy = PowerPolicy(deep_idle_sec=0, llama=FakeLlama())
        self.assertEqual(policy.tick("idle", False)["event"], "enter_deep_idle")
        wake = policy.touch("asr")
        self.assertTrue(wake["was_deep_idle"])
        self.assertTrue(wake["llama_starting"])
        self.assertIsNone(policy.touch("asr"))


if __name__ == "__main__":
    unittest.main()
