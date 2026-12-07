"""Structured display cards must reach only bound, eligible devices."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.device_registry import DeviceRegistry
from utils.output_router import OutputRouter
from utils.scene_profile import SceneProfileStore


class OutputRouterDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.registry = DeviceRegistry(ttl_sec=45)
        self.events = []
        self.router = OutputRouter(
            self.registry, SceneProfileStore(path=""),
            emit_fn=lambda event, card, sids: self.events.append((event, sids)),
        )
        self.card = self.router.make_card(title="提醒", body="请测量血压")

    def test_no_registered_device_does_not_broadcast_or_claim_delivery(self):
        result = self.router.push(self.card, scene="home")
        self.assertEqual(result["delivered"], 0)
        self.assertEqual(result["targets"], [])
        self.assertEqual(self.events, [])

    def test_only_matching_bound_display_receives_card(self):
        self.registry.register("home-display", "kiosk", "home", sid="sid-home")
        self.registry.register("clinic-display", "kiosk", "clinic", sid="sid-clinic")
        self.registry.register("home-unbound", "kiosk", "home")
        self.registry.register("home-speaker", "speaker", "home", sid="sid-speaker")
        result = self.router.push(self.card, scene="home")
        self.assertEqual(result["delivered"], 1)
        self.assertEqual(result["targets"], ["home-display"])
        self.assertEqual(self.events, [("ui_push", ["sid-home"])])

    def test_explicit_target_requires_display_capability_and_binding(self):
        self.registry.register("speaker", "speaker", "home", sid="sid-speaker")
        self.registry.register("unbound", "kiosk", "home")
        for device_id in ("speaker", "unbound", "missing"):
            result = self.router.push(self.card, device_id=device_id)
            self.assertEqual(result["delivered"], 0)
            self.assertEqual(result["targets"], [])
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
