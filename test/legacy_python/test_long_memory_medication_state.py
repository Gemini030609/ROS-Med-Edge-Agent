"""Questions and rejected reminders must not become active prescriptions."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.long_term_memory import LongTermMemoryManager


class MedicationStateTests(unittest.TestCase):
    def test_questions_and_reminders_do_not_start_medication(self):
        with tempfile.TemporaryDirectory() as temp:
            memory = LongTermMemoryManager(temp, auto_followup_enabled=False)
            memory.record_interaction("提醒我晚上八点吃布洛芬800mg", "该剂量已拦截")
            memory.record_interaction("我可以服用布洛芬吗？", "请咨询药师")
            self.assertEqual(memory._load_medications_state()["active"], [])

    def test_explicit_current_use_is_recorded(self):
        with tempfile.TemporaryDirectory() as temp:
            memory = LongTermMemoryManager(temp, auto_followup_enabled=False)
            memory.record_interaction("我正在服用布洛芬200mg", "已记录")
            active = memory._load_medications_state()["active"]
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0]["name"], "布洛芬")

    def test_blocked_advice_does_not_create_followup(self):
        with tempfile.TemporaryDirectory() as temp:
            memory = LongTermMemoryManager(temp)
            memory.record_interaction("提醒我晚上八点吃布洛芬800mg", "用药风险已拦截",
                                      allow_derived_actions=False)
            self.assertEqual(memory._load_medications_state()["active"], [])
            self.assertEqual(memory.list_tasks(include_done=False), [])


if __name__ == "__main__":
    unittest.main()
