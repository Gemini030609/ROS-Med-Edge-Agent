"""Escalation status must describe actual handler outcomes."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.proactive_health_monitor import ProactiveHealthMonitor


class DeliveryStatusTests(unittest.TestCase):
    def test_missing_handlers_are_unconfigured(self):
        monitor = ProactiveHealthMonitor(metric="sbp")
        event = monitor.feed(1.0, 180.0)
        self.assertEqual(
            [step.status for step in event.escalation_steps],
            ["unconfigured", "unconfigured", "unconfigured"],
        )

    def test_channel_failure_does_not_block_next_channel(self):
        reached = []

        def fail(_):
            raise RuntimeError("delivery failed")

        def deliver(_):
            reached.append("emergency")
            return "delivered"

        monitor = ProactiveHealthMonitor(
            metric="sbp",
            channel_handlers={
                "local_voice": lambda _: "queued",
                "family_push": fail,
                "emergency_contact": deliver,
            },
        )
        event = monitor.feed(1.0, 180.0)
        self.assertEqual(
            [step.status for step in event.escalation_steps],
            ["queued", "failed:RuntimeError", "delivered"],
        )
        self.assertEqual(reached, ["emergency"])


if __name__ == "__main__":
    unittest.main()
