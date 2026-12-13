"""Regression checks for reminder wording that appears in ordinary questions."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.agent_core import AgentCore


class ReminderIntentBoundaryTests(unittest.TestCase):
    def test_definition_and_when_question_uses_general_chat(self):
        core = AgentCore()
        with patch.object(core, "_handle_general_chat", side_effect=lambda text, context, result: result) as chat:
            result = core.process("请用四句话依次介绍睡眠卫生的定义、睡前习惯、睡眠环境和何时就医。")
        self.assertEqual(result["intent"], "general_chat")
        chat.assert_called_once()

    def test_explicit_timed_reminder_remains_actionable(self):
        core = AgentCore()
        self.assertEqual(core.process("请定时提醒我喝水")["intent"], "reminder_set")
        self.assertEqual(core.process("帮我定个时间，晚上八点提醒我喝水")["intent"], "reminder_set")


if __name__ == "__main__":
    unittest.main()
