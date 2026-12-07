"""Vision output must explicitly establish skin suitability before risk scoring."""

from pathlib import Path
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))
from med_agent.vision_bridge_node import (
    VisionBridgeNode, _capture_timestamp_iso, _local_multimodal_url,
    _parse_skin_response,
)


class VisionSuitabilityTests(unittest.TestCase):
    def test_capture_timestamp_is_preserved_and_normalized(self):
        seconds = datetime.fromisoformat(_capture_timestamp_iso(1_700_000_000)).timestamp()
        milliseconds = datetime.fromisoformat(
            _capture_timestamp_iso(1_700_000_000_000)).timestamp()
        self.assertAlmostEqual(seconds, 1_700_000_000)
        self.assertAlmostEqual(milliseconds, 1_700_000_000)
        self.assertEqual(
            _capture_timestamp_iso("2023-11-14T22:13:20"),
            "2023-11-14T22:13:20",
        )

    def test_multimodal_endpoint_accepts_only_loopback(self):
        self.assertEqual(
            _local_multimodal_url("http://127.0.0.1:9099", "/v1/chat/completions"),
            "http://127.0.0.1:9099/v1/chat/completions",
        )
        self.assertEqual(
            _local_multimodal_url("http://[::1]:9099", "/v1/chat/completions"),
            "http://[::1]:9099/v1/chat/completions",
        )
        self.assertEqual(
            _local_multimodal_url("http://localhost:9099", "/v1/chat/completions"),
            "http://127.0.0.1:9099/v1/chat/completions",
        )
        for host in ("https://api.deepseek.com", "http://192.168.0.100:9099",
                     "http://127.0.0.1.evil.example:9099", "http://user@localhost:9099"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                _local_multimodal_url(host, "/v1/chat/completions")
        with self.assertRaises(ValueError):
            _local_multimodal_url("http://localhost:9099", "//remote.example/path")

    def test_multimodal_post_never_follows_redirects(self):
        sent = []

        class FakeSession:
            trust_env = False

            def post(self, url, **kwargs):
                sent.append((url, kwargs))
                return SimpleNamespace(status_code=200, json=lambda: {
                    "choices": [{"message": {"content": "ok"}}]})

        node = SimpleNamespace(
            _llm_session=FakeSession(), llm_url="http://127.0.0.1:9099/v1/chat/completions",
            llm_timeout=30.0, llm_model="medgemma-vision",
        )
        self.assertEqual(VisionBridgeNode._call_llm(node, {"messages": []}), "ok")
        self.assertFalse(sent[0][1]["allow_redirects"])
        self.assertFalse(node._llm_session.trust_env)
        self.assertEqual(sent[0][1]["json"]["model"], "medgemma-vision")

    def test_non_skin_scene_has_no_risk_score(self):
        parsed = _parse_skin_response(
            "[• 图像适用性]\n不适用\n这是一张桌面照片。\n"
            "【⚠️ 高风险提醒】请就医")
        self.assertFalse(parsed["image_usable"])
        self.assertEqual(parsed["risk_level"], "unassessed")
        self.assertEqual(parsed["status"], "invalid_image")

    def test_missing_suitability_marker_fails_closed(self):
        parsed = _parse_skin_response("[• 当前观察]\n可见一处红色区域。")
        self.assertFalse(parsed["image_usable"])

    def test_explicit_suitable_image_is_parsed(self):
        parsed = _parse_skin_response(
            "[• 图像适用性]\n适用\n[• 当前观察]\n可见一处红色区域。")
        self.assertTrue(parsed["image_usable"])
        self.assertEqual(parsed["status"], "ok")
        self.assertIn("红色区域", parsed["description"])

    def test_negated_high_risk_section_is_not_high_risk(self):
        parsed = _parse_skin_response(
            "[• 图像适用性]\n适用\n[• 当前观察]\n可见正常面部皮肤。\n"
            "【⚠️ 高风险提醒】\n（无高风险征象）")
        self.assertEqual(parsed["status"], "ok")
        self.assertEqual(parsed["risk_level"], "low")
        self.assertEqual(parsed["risk_detail"], "")

    def test_negated_findings_and_hypothetical_advice_do_not_create_flags(self):
        parsed = _parse_skin_response(
            "[• 图像适用性]\n适用\n[• 当前观察]\n"
            "未见明显不对称，未见出血，颜色均匀。\n"
            "[• 行动建议]\n如果以后出血，请及时就医。")
        self.assertEqual(parsed["risk_flags"], [])
        self.assertEqual(parsed["risk_level"], "low")


if __name__ == "__main__":
    unittest.main()
