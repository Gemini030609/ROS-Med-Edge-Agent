"""Speech summary keeps the safety preface and defers only remaining text."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))
from utils.confidence_gate import apply_confidence_gate, split_spoken_detail


class SpokenDetailTests(unittest.TestCase):
    def test_low_confidence_preface_stays_in_first_playback(self):
        answer = "先记录血压。请复测并记录时间。出现持续不适时联系医生。"
        info = {"confidence": "low", "confidence_score": 0.2}
        gated, _, _ = apply_confidence_gate(answer, info)
        first, detail = split_spoken_detail(answer, gated, info)
        self.assertTrue(first.startswith("以下内容仅供参考"))
        self.assertIn("先记录血压", first)
        self.assertIn("出现持续不适", detail)
        self.assertNotIn("先记录血压", detail)

    def test_high_confidence_long_answer_is_split_without_loss(self):
        answer = "先测量体温。然后记录症状。接着观察变化。必要时咨询医生。"
        info = {"confidence": "high", "confidence_score": 0.9}
        gated, _, _ = apply_confidence_gate(answer, info)
        first, detail = split_spoken_detail(answer, gated, info)
        self.assertEqual(first + detail.removeprefix("下面是详细内容。"), answer)


if __name__ == "__main__":
    unittest.main()
