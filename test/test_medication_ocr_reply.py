"""OCR speech must stay within recognized package and retrieved evidence."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.medication_ocr import extract_medication_name, safe_medication_ocr_reply


class MedicationOcrReplyTests(unittest.TestCase):
    def setUp(self):
        self.ocr = {"drug_name": "布洛芬", "ocr_text": "布洛芬片", "rag_info": "布洛芬用于缓解疼痛"}

    def test_supported_description_can_be_spoken(self):
        self.assertEqual(safe_medication_ocr_reply("布洛芬可用于缓解疼痛。", self.ocr), "布洛芬可用于缓解疼痛。")

    def test_unsupported_dose_is_replaced(self):
        self.assertIn("向医生或药师确认", safe_medication_ocr_reply("布洛芬每天服用800mg。", self.ocr))

    def test_direct_medication_change_is_replaced(self):
        self.assertIn("向医生或药师确认", safe_medication_ocr_reply("建议停药。", self.ocr))

    def test_unrecognized_package_is_not_described_by_model(self):
        self.assertIn("重新拍照", safe_medication_ocr_reply("这是一种安全的药。", {"drug_name": "未能识别"}))

    def test_dose_and_approval_number_are_not_drug_names(self):
        self.assertEqual(extract_medication_name("800mg\n每日两次\n国药准字H12345678"), "")
        self.assertEqual(extract_medication_name("布洛芬片\n200mg"), "布洛芬")


if __name__ == "__main__":
    unittest.main()
