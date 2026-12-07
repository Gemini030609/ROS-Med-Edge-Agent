"""Rejected or incomplete image analyses must not schedule skin followups."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from med_agent.agent_node import AgentNode


class VisionFollowupGateTests(unittest.TestCase):
    def setUp(self):
        self.fake = SimpleNamespace(
            agent=SimpleNamespace(schedule_absolute_task=Mock()),
            _text_pub=SimpleNamespace(publish=Mock()),
            skin_followup_days={"low": 14, "medium": 7, "high": 3, "critical": 3},
            get_logger=lambda: SimpleNamespace(info=lambda *_: None),
        )

    def notify(self, payload):
        AgentNode._on_vision_result(self.fake, SimpleNamespace(data=json.dumps(payload)))

    def test_invalid_image_does_not_schedule(self):
        self.notify({"status": "invalid_image", "image_usable": False,
                     "risk_level": "unassessed", "record_id": None})
        self.fake.agent.schedule_absolute_task.assert_not_called()
        self.fake._text_pub.publish.assert_not_called()

    def test_valid_image_schedules_once(self):
        self.notify({"status": "ok", "image_usable": True,
                     "risk_level": "low", "record_id": 1, "body_part": "面部"})
        self.fake.agent.schedule_absolute_task.assert_called_once()
        self.fake._text_pub.publish.assert_called_once()


if __name__ == "__main__":
    unittest.main()
