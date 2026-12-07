"""Reminder journal durability and daily delivery boundary tests."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.agent_core import AgentCore
from utils.reminder_store import ReminderStore


class ReminderStoreTest(unittest.TestCase):
    def test_schedule_is_durable_before_queue_and_replayed(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ReminderStore(temp)
            core = AgentCore(reminder_store=store)
            result = core.process("提醒我晚上八点吃降压药")
            self.assertEqual(result["intent"], "reminder_set")
            self.assertEqual(len(result["actions"]), 1)
            self.assertEqual(len(core._task_queue), 1)
            self.assertEqual(store.path, str(Path(temp) / "reminder_wal.jsonl"))
            replayed = AgentCore(reminder_store=ReminderStore(temp))
            self.assertEqual(replayed._task_queue[0]["time"], "20:00")
            self.assertEqual(replayed._task_queue[0]["description"], "提醒我晚上八点吃降压药")

    def test_due_reminder_is_not_early_or_repeated_on_same_day(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ReminderStore(temp)
            core = AgentCore(reminder_store=store)
            now = datetime.now()
            later = now + timedelta(minutes=2)
            store.schedule("稍后提醒", later.hour, later.minute)
            self.assertEqual(core.get_due_tasks(), [])
            due = store.schedule("现在提醒", now.hour, now.minute)
            self.assertEqual(core.get_due_tasks(), [due])
            self.assertEqual(core.get_due_tasks(), [])
            core.mark_task_fired(due)
            restarted = AgentCore(reminder_store=ReminderStore(temp))
            self.assertEqual(restarted.get_due_tasks(), [])
            self.assertEqual(restarted._task_queue[-1]["last_fired_date"], now.date().isoformat())

    def test_failed_journal_write_does_not_claim_success(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ReminderStore(temp)
            core = AgentCore(reminder_store=store)
            with patch.object(store, "_append", side_effect=OSError("disk full")):
                result = core.process("提醒我晚上八点吃降压药")
            self.assertEqual(core._task_queue, [])
            self.assertEqual(result["actions"], [])
            self.assertIn("未能保存", result["response_text"])

    def test_incomplete_final_record_is_recovered_without_losing_prior_tasks(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ReminderStore(temp)
            store.schedule("已确认的提醒", 8, 0)
            with open(store.path, "ab") as stream:
                stream.write(b'{"op":"schedule"')
            replayed = ReminderStore(temp)
            self.assertTrue(replayed.recovered_tail)
            self.assertEqual(len(replayed.tasks), 1)
            replayed.schedule("恢复后的提醒", 9, 0)
            self.assertEqual(len(ReminderStore(temp).tasks), 2)

    def test_malformed_complete_record_is_not_silently_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "reminder_wal.jsonl").write_text(
                '{"op":"schedule"\n', encoding="utf-8")
            with self.assertRaises(RuntimeError):
                ReminderStore(temp)


if __name__ == "__main__":
    unittest.main()
