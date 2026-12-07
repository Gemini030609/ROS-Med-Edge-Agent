"""Time unit, clock correction and cerebellum context regressions."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.cerebellum import Cerebellum, FastLoopResult
from utils.health_event_timeline import HealthEventTimeline, ModalityEvent


class TimelineTest(unittest.TestCase):
    def test_mixed_unix_seconds_and_milliseconds_with_device_offsets(self):
        base = 1_700_000_000.0
        events = [
            ModalityEvent("voice", base + 0.2, "microphone", {"text": "头晕"}, 200, "voice"),
            ModalityEvent("vital", (base + 1.0) * 1000, "cuff", {"sbp": 150}, 1000, "vital"),
            ModalityEvent("image", (base - 0.15) * 1000, "camera", {"note": "面色"}, -150, "image"),
        ]
        timeline = HealthEventTimeline(window_gap_ms=500)
        grouped = timeline.aggregate(events)
        self.assertEqual(len(grouped), 1)
        self.assertAlmostEqual(grouped[0].anchor_ts, base * 1000, places=2)
        self.assertEqual(timeline.clock_sync_residual(events, True)["range_ms"], 0.0)
        self.assertEqual(timeline.clock_sync_residual(events, False)["range_ms"], 1150.0)
        self.assertEqual(timeline.alignment_error(grouped[0], True)["max_ms"], 0.0)
        self.assertEqual(timeline.alignment_error(grouped[0], False)["max_ms"], 1150.0)

    def test_window_boundary_and_explicit_relative_seconds(self):
        events = [
            ModalityEvent("voice", 10.0, "a", event_id="a", timestamp_unit="s"),
            ModalityEvent("vital", 10_500.0, "b", event_id="b", timestamp_unit="ms"),
            ModalityEvent("image", 11_001.0, "c", event_id="c", timestamp_unit="ms"),
        ]
        grouped = HealthEventTimeline(window_gap_ms=500).aggregate(events)
        self.assertEqual([[m.event_id for m in g.members] for g in grouped], [["a", "b"], ["c"]])

    def test_unmatched_ground_truth_ids_do_not_count_as_matches(self):
        events = [ModalityEvent("voice", 0, "a", event_id="a"),
                  ModalityEvent("image", 1, "b", event_id="b")]
        score = HealthEventTimeline.pairwise_association_accuracy(events, [], [])
        self.assertEqual(score["tp"], 0)

    def test_invalid_timestamp_unit_is_rejected(self):
        with self.assertRaises(ValueError):
            _ = ModalityEvent("voice", 1, "a", timestamp_unit="minutes").corrected_ts

    def test_context_packet_bounds_continuous_cluster(self):
        events = [ModalityEvent("vital", i, "sensor", {"value": i}, event_id=str(i))
                  for i in range(20)]
        timeline = HealthEventTimeline()
        packet = timeline.build_context_packet(timeline.aggregate(events)[0])
        self.assertEqual(packet["member_count"], 20)
        self.assertEqual(packet["included_count"], 12)
        self.assertEqual([item["value"] for item in packet["data"]["vital"]], list(range(8, 20)))


class StubAgent:
    def get_system_prompt(self):
        return "请根据事实回答"

    def _build_context(self, _user_text):
        return ""


class StubState:
    def resume_prompt_suffix(self):
        return ""


class CerebellumContextTest(unittest.TestCase):
    def test_recent_packet_reaches_health_turn_only(self):
        loop = Cerebellum(
            agent_core=StubAgent(), cerebrum=None, router=None, privacy=None,
            state_sync=StubState(), edge_controller=None, knowledge_base=None,
        )
        packet = {"event_id": "HE-001", "modalities": ["voice", "vital"],
                  "data": {"voice": [{"text": "头晕"}], "vital": [{"sbp": 150}]}}
        self.assertTrue(loop.set_health_event_packet(packet))
        fast = FastLoopResult(handled=False, intent="general_chat", agent_result={})
        health_prompt, _, _, _ = loop._build_context("刚才血压怎么样", fast, {})
        self.assertIn("[近期多模态健康事件]", health_prompt)
        self.assertEqual(json.loads(health_prompt.split("[近期多模态健康事件]\n", 1)[1])["data"], packet["data"])
        unrelated_prompt, _, _, _ = loop._build_context("今天天气怎么样", fast, {})
        self.assertNotIn("近期多模态健康事件", unrelated_prompt)

        class CloudRouter:
            def route(self, **_kwargs):
                from utils.dynamic_router import RouteDecision
                return RouteDecision("cloud", "test", "complex", 0.9, "low",
                                     "excellent", True, True, False)

        loop.router = CloudRouter()
        route = loop.decide_route("请总结健康事件", "health_report", [], health_prompt, {})
        self.assertEqual(route.target, "local")
        self.assertFalse(route.allow_cloud)

    def test_oversize_packet_is_not_injected(self):
        loop = Cerebellum(
            agent_core=StubAgent(), cerebrum=None, router=None, privacy=None,
            state_sync=StubState(), edge_controller=None, knowledge_base=None,
        )
        self.assertFalse(loop.set_health_event_packet({
            "modalities": ["image"], "data": {"image": [{"raw": "a" * 5000}]}}))


if __name__ == "__main__":
    unittest.main()
