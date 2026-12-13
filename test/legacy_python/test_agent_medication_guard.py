"""Medication reminders with explicit drugs are reviewed before scheduling."""

import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.agent_core import AgentCore
from utils.medication_safety_guard import MedicationSafetyGuard


class MedicationReminderGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.audit = Path(self.temp.name) / "audit.jsonl"
        self.guard = MedicationSafetyGuard(audit_log_path=str(self.audit))

    def test_overdose_blocks_reminder_before_queueing(self):
        core = AgentCore(medication_guard=self.guard)
        result = core.process("提醒我晚上八点吃布洛芬800mg，每日三次")
        self.assertEqual(result["intent"], "reminder_set")
        self.assertEqual(result["actions"], [])
        self.assertEqual(core._task_queue, [])
        self.assertFalse(result["medication_safety"]["allowed"])
        self.assertTrue(result["medication_safety"]["audited"])
        self.assertIn("已拦截", result["response_text"])
        self.assertLess(len(result["tts_text"]), len(result["response_text"]))
        self.assertEqual(len(self.audit.read_text(encoding="utf-8").splitlines()), 1)

    def test_current_medications_are_passed_as_names(self):
        class Memory:
            def _load_profile(self):
                return {"health_conditions": ["胃溃疡"]}

            def _load_medications_state(self):
                return {"active": [{"name": "阿司匹林"}]}

        core = AgentCore(long_memory=Memory(), medication_guard=self.guard)
        result = core.process("提醒我晚上八点吃布洛芬200mg")
        rules = {item["rule"] for item in result["medication_safety"]["violations"]}
        self.assertIn("drug_interaction", rules)
        self.assertIn("contraindication", rules)
        self.assertEqual(core._task_queue, [])

    def test_combined_patent_example_blocks_and_audits(self):
        decision = self.guard.review({
            "drug": "布洛芬", "dose_mg": 600, "frequency_per_day": 3,
            "patient": {"current_medications": ["阿司匹林"], "conditions": ["胃溃疡"]},
        })
        self.assertFalse(decision.allowed)
        self.assertTrue(decision.audited)
        self.assertEqual({"dose_single_over_limit", "dose_daily_over_limit",
                          "drug_interaction", "contraindication"},
                         {item.rule for item in decision.violations})

    def test_invalid_dose_values_fail_closed_with_valid_audit(self):
        for dose, frequency in ((math.nan, 1), (-1, 1), (0, 1), ("bad", 1),
                                (200, math.inf), (200, 0), (200, "bad"), (None, "bad")):
            with self.subTest(dose=dose, frequency=frequency):
                decision = self.guard.review({"drug": "布洛芬", "dose_mg": dose,
                                              "frequency_per_day": frequency})
                self.assertFalse(decision.allowed)
                self.assertTrue(decision.audited)
                self.assertIn("invalid_dose", {item.rule for item in decision.violations})
        for line in self.audit.read_text(encoding="utf-8").splitlines():
            json.loads(line, parse_constant=lambda value: self.fail(f"non-standard JSON: {value}"))

    def test_single_string_patient_fields_are_checked(self):
        decision = self.guard.review({
            "drug": "布洛芬", "dose_mg": 200,
            "patient": {"current_medications": "阿司匹林", "conditions": "胃溃疡"},
        })
        self.assertFalse(decision.allowed)
        self.assertIn("drug_interaction", {item.rule for item in decision.violations})
        self.assertIn("contraindication", {item.rule for item in decision.violations})

    def test_malformed_patient_and_age_fail_closed(self):
        for patient in ("胃溃疡", {"current_medications": 42}, {"age": "unknown"},
                        {"age": math.nan}, {"age": ""}):
            with self.subTest(patient=patient):
                decision = self.guard.review({"drug": "布洛芬", "dose_mg": 200,
                                              "patient": patient})
                self.assertFalse(decision.allowed)
                self.assertTrue(decision.audited)
                self.assertTrue({"invalid_patient", "invalid_age"} &
                                {item.rule for item in decision.violations})

    def test_grams_are_converted_to_milligrams(self):
        core = AgentCore(medication_guard=self.guard)
        result = core.process("提醒我晚上八点吃布洛芬0.8g")
        self.assertFalse(result["medication_safety"]["allowed"])
        self.assertEqual(core._task_queue, [])
        audit = json.loads(self.audit.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(audit["request"]["dose_mg"], 800)

    def test_safe_explicit_drug_and_generic_reminder_can_queue(self):
        core = AgentCore(medication_guard=self.guard)
        explicit = core.process("提醒我晚上八点吃布洛芬200mg")
        generic = core.process("提醒我晚上八点吃降压药")
        self.assertEqual(len(core._task_queue), 2)
        self.assertEqual(len(explicit["actions"]), 1)
        self.assertEqual(len(generic["actions"]), 1)
        self.assertEqual(len(self.audit.read_text(encoding="utf-8").splitlines()), 1)

    def test_named_drug_without_dose_does_not_claim_dose_checked(self):
        core = AgentCore(medication_guard=self.guard)
        result = core.process("提醒我晚上八点吃布洛芬")
        self.assertEqual(len(core._task_queue), 1)
        self.assertIn("dose_not_evaluated", {
            item["rule"] for item in result["medication_safety"]["violations"]
        })
        audit = json.loads(self.audit.read_text(encoding="utf-8").splitlines()[0])
        self.assertIsNone(audit["request"]["dose_mg"])

    def test_invalid_reminder_time_does_not_queue(self):
        core = AgentCore(medication_guard=self.guard)
        result = core.process("提醒我晚上二十五点吃布洛芬800mg")
        self.assertEqual(core._task_queue, [])
        self.assertEqual(result["actions"], [])

    def test_existing_drug_reminder_is_not_duplicate_therapy(self):
        class Memory:
            def _load_profile(self):
                return {}

            def _load_medications_state(self):
                return {"active": [{"name": "布洛芬"}]}

        core = AgentCore(long_memory=Memory(), medication_guard=self.guard)
        result = core.process("提醒我晚上八点吃布洛芬200mg")
        self.assertEqual(len(core._task_queue), 1)
        self.assertNotIn("duplicate_medication", {
            item["rule"] for item in result["medication_safety"]["violations"]
        })

    def test_renal_status_from_profile_is_checked(self):
        class Memory:
            def _load_profile(self):
                return {"renal_function": "肾功能不全"}

            def _load_medications_state(self):
                return {"active": []}

        core = AgentCore(long_memory=Memory(), medication_guard=self.guard)
        result = core.process("提醒我晚上八点吃布洛芬200mg")
        self.assertFalse(result["medication_safety"]["allowed"])
        self.assertIn("contraindication", {
            item["rule"] for item in result["medication_safety"]["violations"]
        })

    def test_configured_age_and_breastfeeding_rules(self):
        rules = json.loads(Path(self.guard.rules_path).read_text(encoding="utf-8"))
        rules["drugs"]["布洛芬"].update({"min_age": 18, "contraindicated_breastfeeding": True})
        rules_path = Path(self.temp.name) / "rules.json"
        rules_path.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
        guard = MedicationSafetyGuard(rules_path=str(rules_path), audit_log_path=str(self.audit))
        decision = guard.review({"drug": "布洛芬", "dose_mg": 200,
                                 "patient": {"age": 17, "breastfeeding": True}})
        self.assertEqual({"contraindication_age", "contraindication_breastfeeding"},
                         {item.rule for item in decision.violations})

    def test_known_breastfeeding_without_drug_rule_blocks_reminder(self):
        class Memory:
            def _load_profile(self):
                return {"breastfeeding": True}

            def _load_medications_state(self):
                return {"active": []}

        core = AgentCore(long_memory=Memory(), medication_guard=self.guard)
        result = core.process("提醒我晚上八点吃布洛芬200mg")
        self.assertEqual(core._task_queue, [])
        self.assertEqual(result["actions"], [])
        self.assertFalse(result["medication_safety"]["allowed"])
        self.assertIn("breastfeeding_rule_unavailable", {
            item["rule"] for item in result["medication_safety"]["violations"]
        })
        self.assertIn("信息不足", result["response_text"])

    def test_known_pregnancy_without_drug_rule_requires_review(self):
        decision = self.guard.review({
            "drug": "氨氯地平", "dose_mg": 5,
            "patient": {"pregnant": "true"},
        })
        self.assertFalse(decision.allowed)
        self.assertIn("pregnancy_rule_unavailable", {
            item.rule for item in decision.violations
        })
        not_pregnant = self.guard.review({
            "drug": "氨氯地平", "dose_mg": 5,
            "patient": {"pregnant": "false"},
        })
        self.assertTrue(not_pregnant.allowed)

    def test_string_false_profile_is_not_treated_as_pregnant(self):
        class Memory:
            def _load_profile(self):
                return {"pregnant": "false", "breastfeeding": "false"}

            def _load_medications_state(self):
                return {"active": []}

        core = AgentCore(long_memory=Memory(), medication_guard=self.guard)
        result = core.process("提醒我晚上八点吃氨氯地平5mg")
        self.assertTrue(result["medication_safety"]["allowed"])
        self.assertEqual(len(core._task_queue), 1)

    def test_reminder_time_period_applies_to_digits_and_chinese_numerals(self):
        cases = (
            ("提醒我下午3点喝水", (15, 0)),
            ("提醒我晚上8点半喝水", (20, 30)),
            ("提醒我晚上八点喝水", (20, 0)),
            ("提醒我晚上八点半喝水", (20, 30)),
            ("提醒我凌晨12点喝水", (0, 0)),
            ("提醒我晚上12点喝水", (0, 0)),
            ("提醒我下午12点喝水", (12, 0)),
            ("提醒我早上8点喝水", (8, 0)),
        )
        for utterance, expected in cases:
            with self.subTest(utterance=utterance):
                core = AgentCore()
                result = core.process(utterance)
                action = result["actions"][0]
                self.assertEqual((action["hour"], action["minute"]), expected)


if __name__ == "__main__":
    unittest.main()
