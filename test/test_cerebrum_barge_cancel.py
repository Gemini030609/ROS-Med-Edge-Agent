"""An interrupted buffered model request releases its token stream."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.cerebrum import DualCerebrum


class BargeCancelTests(unittest.TestCase):
    def test_buffered_turn_collects_complete_text(self):
        class Model:
            def chat_completion_stream(self, *args, **kwargs):
                yield "第一段"
                yield "第二段"

        result = DualCerebrum(Model()).reason(
            [{"role": "user", "content": "问题"}], stream=False,
            cancel_check=lambda: False)
        self.assertEqual(result.text, "第一段第二段")
        self.assertTrue(result.ok)
        self.assertFalse(result.streamed)

    def test_buffered_turn_closes_stream_after_interrupt(self):
        state = {"closed": False, "checks": 0}

        class Model:
            def chat_completion(self, *args, **kwargs):
                raise AssertionError("buffered request must use cancelable transport")

            def chat_completion_stream(self, *args, **kwargs):
                try:
                    yield "第一段"
                    yield "第二段"
                finally:
                    state["closed"] = True

        def interrupted():
            state["checks"] += 1
            return state["checks"] >= 2

        result = DualCerebrum(Model()).reason(
            [{"role": "user", "content": "问题"}], stream=False,
            cancel_check=interrupted)
        self.assertEqual(result.error, "cancelled")
        self.assertFalse(result.streamed)
        self.assertTrue(state["closed"])


if __name__ == "__main__":
    unittest.main()
