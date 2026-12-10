"""HITL side effect boundary tests."""

import tempfile
import unittest
from pathlib import Path

from utils.agent_core import AgentCore
from utils.human_approval import HumanApprovalGate
from utils.reminder_store import ReminderStore


class HumanApprovalTest(unittest.TestCase):
    def test_reminder_is_not_written_until_web_approval_and_is_one_shot(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ReminderStore(temp)
            gate = HumanApprovalGate(str(Path(temp) / "approval.jsonl"))
            core = AgentCore(reminder_store=store, approval_gate=gate)
            result = core.process("提醒我晚上八点吃药")
            self.assertEqual(store.tasks, [])
            request_id = result["approval_request"]["request_id"]
            self.assertEqual(core.resolve_reminder_approval(request_id, True, "voice")["status"],
                             "channel_not_allowed")
            self.assertEqual(core.resolve_reminder_approval(request_id, True, "web")["status"],
                             "executed")
            self.assertEqual(len(store.tasks), 1)
            self.assertEqual(core.resolve_reminder_approval(request_id, True, "web")["status"],
                             "stale")

    def test_voice_phrase_is_strict_and_regular_speech_does_not_consume_request(self):
        self.assertIsNone(HumanApprovalGate.voice_decision("确认设置提醒"))
        self.assertEqual(HumanApprovalGate.voice_decision("确认设置。"), True)
        self.assertEqual(HumanApprovalGate.voice_decision("取消设置"), False)

    def test_web_decision_signature_binds_request_and_decision(self):
        secret = b"x" * 32
        signature = HumanApprovalGate.sign_web_decision(secret, "request-one", True)
        self.assertTrue(HumanApprovalGate.verify_web_decision(
            secret, "request-one", True, signature))
        self.assertFalse(HumanApprovalGate.verify_web_decision(
            secret, "request-two", True, signature))
        self.assertFalse(HumanApprovalGate.verify_web_decision(
            secret, "request-one", False, signature))

    def test_ordinary_reminder_voice_approval_and_cancel_have_expected_effects(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ReminderStore(temp)
            gate = HumanApprovalGate(str(Path(temp) / "approval.jsonl"))
            core = AgentCore(reminder_store=store, approval_gate=gate)
            result = core.process("提醒我明天早上八点喝水")
            request_id = result["approval_request"]["request_id"]
            self.assertEqual(core.resolve_reminder_approval(request_id, False, "voice")["status"],
                             "rejected")
            self.assertEqual(store.tasks, [])
            result = core.process("提醒我明天早上九点散步")
            request_id = result["approval_request"]["request_id"]
            self.assertEqual(core.resolve_reminder_approval(request_id, True, "voice")["status"],
                             "executed")
            self.assertEqual(len(store.tasks), 1)

    def test_medication_reminder_without_gate_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ReminderStore(temp)
            core = AgentCore(reminder_store=store)
            result = core.process("提醒我晚上八点吃药")
            self.assertEqual(store.tasks, [])
            self.assertIn("网页控制端", result["response_text"])

    def test_tool_dispatch_also_requires_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ReminderStore(temp)
            gate = HumanApprovalGate(str(Path(temp) / "approval.jsonl"))
            core = AgentCore(reminder_store=store, approval_gate=gate)
            result = {"actions": [], "response_text": "", "tts_text": ""}
            core._execute_tool("schedule_reminder", {"hour": 8, "minute": 30,
                                                  "description": "提醒我吃药"},
                               result, "提醒我吃药")
            self.assertEqual(store.tasks, [])
            self.assertEqual(result["approval_request"]["payload"]["hour"], 8)
            self.assertEqual(result["approval_request"]["channels"], ["web"])


if __name__ == "__main__":
    unittest.main()
