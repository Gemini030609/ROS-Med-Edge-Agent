"""Vosk word spacing must not prevent a configured wake phrase."""

import unittest

from med_agent.asr_node import ASRNode


class WakePrefixTests(unittest.TestCase):
    def test_compact_wake_and_command(self):
        wake, command = ASRNode._strip_wake_prefix("你好你好提醒我喝水")
        self.assertEqual(wake, "你好你好")
        self.assertEqual(command, "提醒我喝水")

    def test_vosk_spaced_wake_and_command(self):
        wake, command = ASRNode._strip_wake_prefix("你好 你好 提醒 我 喝水")
        self.assertEqual(wake, "你好 你好")
        self.assertEqual(command, "提醒 我 喝水")

    def test_partial_wake_is_not_accepted(self):
        self.assertEqual(ASRNode._strip_wake_prefix("你好 提醒我喝水"), (None, None))


if __name__ == "__main__":
    unittest.main()
