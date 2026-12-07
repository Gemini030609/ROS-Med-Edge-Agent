"""ASR stays busy until playback completes or the bounded fallback expires."""

import unittest
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch

from med_agent.asr_node import ASRNode


def fake_node():
    events = []
    node = SimpleNamespace(
        _busy=True,
        _task_done_seen=False,
        _task_done_at=None,
        _pending_turn_id=None,
        _completed_tts_turns=set(),
        _sent_at=9.0,
        _input_hash=hashlib.sha256(b'hello').hexdigest(),
        playback_gate_timeout_sec=60.0,
        task_gate_timeout_sec=120.0,
        get_logger=lambda: SimpleNamespace(info=events.append),
    )
    node._unlock_after_playback = lambda reason: ASRNode._unlock_after_playback(node, reason)
    return node, events


def task_done(turn_id='current', started_at=9.1, text='hello', tts_expected=True):
    return SimpleNamespace(data=json.dumps({
        'turn_id': turn_id,
        'started_at': started_at,
        'input_hash': hashlib.sha256(text.encode()).hexdigest(),
        'input_text': text,
        'tts_expected': tts_expected,
    }))


def playback_done(turn_id='current'):
    return SimpleNamespace(data=json.dumps({'turn_id': turn_id, 'status': 'done'}))


class AsrPlaybackGateTests(unittest.TestCase):
    def test_task_done_waits_for_playback_without_blocking(self):
        node, _ = fake_node()
        with patch("med_agent.asr_node.time.monotonic", return_value=10.0):
            ASRNode._on_task_done(node, task_done())
        self.assertTrue(node._busy)
        self.assertEqual(node._task_done_at, 10.0)
        ASRNode._on_playback_done(node, playback_done())
        self.assertFalse(node._busy)

    def test_playback_event_before_task_done_cannot_unlock(self):
        node, _ = fake_node()
        ASRNode._on_playback_done(node, playback_done())
        with patch("med_agent.asr_node.time.monotonic", return_value=10.0):
            ASRNode._on_task_done(node, task_done())
        self.assertFalse(node._busy)

    def test_missing_playback_event_uses_timeout(self):
        node, _ = fake_node()
        with patch("med_agent.asr_node.time.monotonic", return_value=10.0):
            ASRNode._on_task_done(node, task_done())
            ASRNode._poll_playback_gate(node)
        self.assertTrue(node._busy)
        with patch("med_agent.asr_node.time.monotonic", return_value=70.0):
            ASRNode._poll_playback_gate(node)
        self.assertFalse(node._busy)

    def test_late_event_after_previous_turn_unlock_does_not_change_idle_state(self):
        node, _ = fake_node()
        with patch("med_agent.asr_node.time.monotonic", return_value=10.0):
            ASRNode._on_task_done(node, task_done())
        ASRNode._on_playback_done(node, playback_done())
        self.assertFalse(node._busy)
        ASRNode._on_playback_done(node, playback_done('old'))
        self.assertFalse(node._busy)

    def test_old_playback_cannot_unlock_new_turn(self):
        node, _ = fake_node()
        with patch("med_agent.asr_node.time.monotonic", return_value=10.0):
            ASRNode._on_task_done(node, task_done())
        ASRNode._on_playback_done(node, playback_done('old'))
        self.assertTrue(node._busy)
        ASRNode._on_playback_done(node, playback_done())
        self.assertFalse(node._busy)

    def test_old_task_done_cannot_bind_new_turn(self):
        node, _ = fake_node()
        ASRNode._on_task_done(node, task_done('old', started_at=8.0))
        self.assertFalse(node._task_done_seen)
        ASRNode._on_task_done(node, task_done('web', text='another'))
        self.assertFalse(node._task_done_seen)

    def test_missing_task_done_uses_timeout(self):
        node, _ = fake_node()
        with patch("med_agent.asr_node.time.monotonic", return_value=129.0):
            ASRNode._poll_playback_gate(node)
        self.assertFalse(node._busy)


if __name__ == "__main__":
    unittest.main()
