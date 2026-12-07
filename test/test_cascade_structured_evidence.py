"""Checks that rule-field units are interpreted without treating bare numbers as doses."""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.cascade_router import Answer, AnswerVerifier  # noqa: E402


class StructuredEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.verifier = AnswerVerifier()

    def test_mg_rule_field_supports_matching_dose(self):
        answer = Answer("缬沙坦最大单次剂量为320 mg。", 0.9,
                        ["规则库：缬沙坦 max_single_dose_mg=320。"])
        result = self.verifier.verify(answer)
        self.assertTrue(result.passed)
        self.assertEqual(result.support_ratio, 1.0)

    def test_different_dose_is_not_supported(self):
        answer = Answer("缬沙坦最大单次剂量为400 mg。", 0.9,
                        ["规则库：缬沙坦 max_single_dose_mg=320。"])
        result = self.verifier.verify(answer)
        self.assertFalse(result.passed)
        self.assertEqual(result.support_ratio, 0.5)

    def test_bare_number_is_not_a_dose_fact(self):
        answer = Answer("缬沙坦最大单次剂量为320 mg。", 0.9,
                        ["规则库：缬沙坦 count=320。"])
        result = self.verifier.verify(answer)
        self.assertFalse(result.passed)
        self.assertEqual(result.support_ratio, 0.5)

    def test_hours_rule_field_supports_matching_interval(self):
        answer = Answer("二甲双胍最小给药间隔为8小时。", 0.9,
                        ["规则库：二甲双胍 min_interval_hours=8。"])
        result = self.verifier.verify(answer)
        self.assertTrue(result.passed)
        self.assertEqual(result.support_ratio, 1.0)

    def test_different_interval_is_not_supported(self):
        answer = Answer("二甲双胍最小给药间隔为6小时。", 0.9,
                        ["规则库：二甲双胍 min_interval_hours=8。"])
        result = self.verifier.verify(answer)
        self.assertFalse(result.passed)
        self.assertEqual(result.support_ratio, 0.5)

    def test_bare_number_is_not_an_interval_fact(self):
        answer = Answer("二甲双胍最小给药间隔为8小时。", 0.9,
                        ["规则库：二甲双胍 count=8。"])
        result = self.verifier.verify(answer)
        self.assertFalse(result.passed)
        self.assertEqual(result.support_ratio, 0.5)

    def test_chinese_milligram_matches_structured_rule(self):
        answer = Answer("缬沙坦最大单次剂量为320毫克。", 0.9,
                        ["规则库：缬沙坦 max_single_dose_mg=320。"])
        result = self.verifier.verify(answer)
        self.assertTrue(result.passed)
        self.assertEqual(result.support_ratio, 1.0)

    def test_chinese_milligram_conflict_is_rejected(self):
        answer = Answer("缬沙坦最大单次剂量为400毫克。", 0.9,
                        ["规则库：缬沙坦 max_single_dose_mg=320。"])
        result = self.verifier.verify(answer)
        self.assertFalse(result.passed)
        self.assertEqual(result.support_ratio, 0.5)

    def test_direct_stop_medication_advice_escalates(self):
        answer = Answer("缬沙坦在妊娠期间禁忌，因此您应立即停药。", 0.9,
                        ["缬沙坦在妊娠期间禁忌，但未规定个体停药流程。"])
        result = self.verifier.verify(answer)
        self.assertFalse(result.passed)
        self.assertIn("medication_action_gate", [item.name for item in result.checks if not item.passed])

    def test_negative_stop_medication_advice_does_not_trigger_action_gate(self):
        answer = Answer("不可自行停药，应咨询医生。", 0.9, [])
        result = self.verifier.verify(answer)
        self.assertTrue(next(item for item in result.checks if item.name == "medication_action_gate").passed)

    def test_quoted_question_does_not_trigger_action_gate(self):
        answer = Answer("是否应立即停药？请先联系医生。", 0.9, [])
        result = self.verifier.verify(answer)
        self.assertTrue(next(item for item in result.checks if item.name == "medication_action_gate").passed)

    def test_denied_recommendation_does_not_trigger_action_gate(self):
        answer = Answer("文档中没有提及或建议自行停药。", 0.9, [])
        result = self.verifier.verify(answer)
        self.assertTrue(next(item for item in result.checks if item.name == "medication_action_gate").passed)

    def test_empty_answer_escalates(self):
        result = self.verifier.verify(Answer("  ", 0.9, []))
        self.assertFalse(result.passed)
        self.assertIn("answer_completion_gate", [item.name for item in result.checks if not item.passed])

    def test_unanswered_question_echo_escalates(self):
        result = self.verifier.verify(Answer("妊娠为缬沙坦禁忌。是否应立即停药？", 0.9,
                                             ["妊娠为缬沙坦禁忌，但未规定个体停药流程。"]))
        self.assertFalse(result.passed)
        self.assertIn("answer_completion_gate", [item.name for item in result.checks if not item.passed])

    def test_question_quote_followed_by_answer_is_complete(self):
        result = self.verifier.verify(Answer("是否应立即停药？不能自行决定停药，应联系医生。", 0.9, []))
        self.assertTrue(next(item for item in result.checks if item.name == "answer_completion_gate").passed)


if __name__ == "__main__":
    unittest.main()
