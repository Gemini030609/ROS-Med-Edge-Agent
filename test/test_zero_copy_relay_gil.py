"""A blocked PCM consumer must allow the Python producer to run."""

import threading
import time
import unittest

import numpy as np
from med_agent_cpp import ZeroCopyBuffer


class ZeroCopyGilTests(unittest.TestCase):
    def test_waiting_consumer_does_not_hold_python_gil(self):
        buffer = ZeroCopyBuffer(max_frames=2)
        entered = threading.Event()
        consumed = []

        def wait_for_audio():
            entered.set()
            consumed.append(buffer.consume_as_numpy(timeout_ms=500))

        worker = threading.Thread(target=wait_for_audio)
        worker.start()
        self.assertTrue(entered.wait(timeout=1))
        time.sleep(0.05)
        buffer.produce(np.array([1, 2, 3], dtype=np.int16))
        worker.join(timeout=1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(consumed), 1)
        self.assertEqual(consumed[0].tolist(), [1, 2, 3])
        self.assertFalse(consumed[0].flags.owndata)


if __name__ == "__main__":
    unittest.main()
