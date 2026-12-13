"""Check volume validation and PCM gain at boundary values."""

import unittest
from types import SimpleNamespace

import numpy as np

from med_agent.tts_node import TTSNode


class TtsVolumeTests(unittest.TestCase):
    def test_gain_and_silence(self):
        pcm = np.array([-32768, -1000, 0, 1000, 32767], dtype=np.int16)
        np.testing.assert_array_equal(TTSNode._scale_pcm(pcm, 100), pcm)
        np.testing.assert_array_equal(TTSNode._scale_pcm(pcm, 50),
                                      [-16384, -500, 0, 500, 16384])
        np.testing.assert_array_equal(TTSNode._scale_pcm(pcm, 0), np.zeros_like(pcm))

    def test_ros_commands_are_bounded(self):
        states = []
        node = SimpleNamespace(volume_percent=100,
                               _volume_state_pub=SimpleNamespace(
                                   publish=lambda msg: states.append(msg.data)))
        for invalid in ("-1", "101", "10.5", "1e2", "true"):
            TTSNode._on_volume_control(node, SimpleNamespace(data=invalid))
        self.assertEqual((node.volume_percent, states), (100, []))
        TTSNode._on_volume_control(node, SimpleNamespace(data="35"))
        self.assertEqual((node.volume_percent, states), (35, ["35"]))


if __name__ == "__main__":
    unittest.main()
