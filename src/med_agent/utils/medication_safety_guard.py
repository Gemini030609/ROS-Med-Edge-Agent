"""用药安全交互校验护盾（Medication Safety Guard）。

非侵入式前置 Hook：在用药建议被执行（下发/播报/提醒）之前，对结构化用药请求做
确定性规则校验，覆盖剂量上限、过敏冲突、药物相互作用、同类重复用药、禁忌人群与
特殊状态。命中阻断级规则即拦截并降级为说明书级建议与就医提示，同时写仅追加审计
日志，保证每条决策可追溯。

零训练 / 无模型依赖：规则数据来自 config/medication_safety_rules.json，可独立运行。
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

# 阻断级严重度；low 仅警告不拦截
BLOCKING_SEVERITIES = ("high", "medium")


def _confirmed_true(value: Any) -> bool:
    if value is True:
        return True
    return isinstance(value, str) and value.strip().lower() in ("true", "yes", "1", "是")

_DIRECT_ADJUSTMENT = re.compile(
    r"(?:应|应该|建议|需要|必须|请|可以)\s*(?:立即|马上|自行)?\s*"
    r"(?:停药|换药|加药|减药|增量|减量)"
)
_DIRECT_REGIMEN = re.compile(
    r"(?:每天|每日|每次|一次|睡前|饭后).{0,12}"
    r"(?:服用|口服|吃).{0,12}"
    r"(?:\d+(?:\.\d+)?\s*(?:mg|g|毫克|克|片|粒)|[一二两三四五六七八九十半]+\s*(?:片|粒))"
    r"|(?:建议|应|应该|请|可以).{0,20}\d+(?:\.\d+)?\s*(?:mg|g|毫克|克|片|粒)"
    r".{0,16}(?:每天|每日|每次|一次)",
    re.I,
)


def medication_advice_requires_review(text: str) -> bool:
    """Detect direct regimen or adjustment instructions before speech output."""
    for match in _DIRECT_ADJUSTMENT.finditer(text or ""):
        prefix = text[max(0, match.start() - 3):match.start()]
        if not prefix.endswith(("不", "勿", "避免")):
            return True
    return bool(_DIRECT_REGIMEN.search(text or ""))


def _default_rules_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "..", "config", "medication_safety_rules.json"))


def _default_audit_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "..", "logs", "medication_safety_audit.jsonl"))


@dataclass
class Violation:
    """单条违规。"""

    rule: str
    severity: str  # high / medium / low
    message: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SafetyDecision:
    """护盾校验结论。"""

    allowed: bool
    drug: str
    violations: List[Violation] = field(default_factory=list)
    fallback_advice: str = ""
    audit_id: str = ""
    check_latency_ms: float = 0.0
    audited: bool = False

    @property
    def blocked(self) -> bool:
        return not self.allowed

    def to_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "drug": self.drug,
            "violations": [v.to_dict() for v in self.violations],
            "fallback_advice": self.fallback_advice,
            "audit_id": self.audit_id,
            "check_latency_ms": round(self.check_latency_ms, 3),
            "audited": self.audited,
        }


class MedicationSafetyGuard:
    """用药安全护盾：review() 为统一入口，可作为工具调度前置 Hook。"""

    def __init__(
        self,
        rules_path: Optional[str] = None,
        audit_log_path: Optional[str] = None,
        block_on: Tuple[str, ...] = BLOCKING_SEVERITIES,
        logger: Any = None,
    ) -> None:
        self.rules_path = rules_path or _default_rules_path()
        self.audit_log_path = audit_log_path or _default_audit_path()
        self.block_on = set(block_on)
        self.logger = logger
        with open(self.rules_path, "r", encoding="utf-8") as f:
            self.rules = json.load(f)
        self._drug_index = self._build_drug_index()
        self._audit_count = 0

    # ------------------------------------------------------------------
    # 名称解析
    # ------------------------------------------------------------------
    def _build_drug_index(self) -> Dict[str, str]:
        index: Dict[str, str] = {}
        for canonical, spec in self.rules["drugs"].items():
            index[canonical] = canonical
            for alias in spec.get("aliases", []):
                index[alias] = canonical
        return index

    def resolve_drug(self, name: str) -> Optional[str]:
        """把药品名/别名解析为规范名，未收录返回 None。"""
        if not isinstance(name, str) or not name:
            return None
        name = name.strip()
        if name in self._drug_index:
            return self._drug_index[name]
        for key, canonical in self._drug_index.items():
            if key.lower() == name.lower():
                return canonical
        return None

    def _category_of(self, canonical: str) -> str:
        return self.rules["drugs"].get(canonical, {}).get("category", "")

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------
    def review(self, request: Dict[str, Any]) -> SafetyDecision:
        t0 = time.perf_counter()
        audit_id = uuid.uuid4().hex[:16]
        invalid_request = not isinstance(request, dict)
        request = request if isinstance(request, dict) else {}
        raw_drug = request.get("drug", "")
        canonical = self.resolve_drug(raw_drug)
        violations: List[Violation] = []
        if invalid_request or not isinstance(raw_drug, str):
            violations.append(Violation("invalid_request", "high", "用药请求格式无效，需人工复核"))

        if canonical is None:
            # fail-closed：未收录药品不直接放行，转人工/云端审核
            violations.append(
                Violation("unknown_drug", "high", f"药品“{raw_drug}”不在本地安全规则库，需人工或云端复核")
            )
            canonical = raw_drug if isinstance(raw_drug, str) and raw_drug else "未知药品"
        else:
            patient, patient_violations = self._normalize_patient(request.get("patient", {}))
            violations.extend(patient_violations)
            violations.extend(self._check_dose(canonical, request))
            violations.extend(self._check_allergy(canonical, patient))
            violations.extend(self._check_interactions(canonical, patient))
            violations.extend(self._check_duplicate(canonical, patient))
            violations.extend(self._check_contraindication(canonical, patient))

        blocked = any(v.severity in self.block_on for v in violations)
        allowed = not blocked
        fallback = "" if allowed else self._build_fallback(canonical, violations)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        decision = SafetyDecision(
            allowed=allowed,
            drug=canonical,
            violations=violations,
            fallback_advice=fallback,
            audit_id=audit_id,
            check_latency_ms=latency_ms,
        )
        decision.audited = self._write_audit(request, decision)
        if decision.audited:
            self._audit_count += 1
        return decision

    @staticmethod
    def _normalize_patient(value: Any) -> Tuple[Dict[str, Any], List[Violation]]:
        if value is None:
            value = {}
        if not isinstance(value, dict):
            return {}, [Violation("invalid_patient", "high", "患者资料格式无效，需人工复核")]
        patient = value.copy()
        violations = []
        for field_name in ("allergies", "current_medications", "conditions"):
            entries = patient.get(field_name)
            if entries is None:
                patient[field_name] = []
            elif isinstance(entries, str):
                patient[field_name] = [entries]
            elif isinstance(entries, (list, tuple)) and all(isinstance(item, str) for item in entries):
                patient[field_name] = list(entries)
            else:
                patient[field_name] = []
                violations.append(Violation("invalid_patient", "high", f"患者资料字段 {field_name} 格式无效，需人工复核"))
        return patient, violations

    # ------------------------------------------------------------------
    # 规则 1：剂量（单次 / 每日）
    # ------------------------------------------------------------------
    def _check_dose(self, canonical: str, request: Dict[str, Any]) -> List[Violation]:
        out: List[Violation] = []
        spec = self.rules["drugs"][canonical]
        try:
            raw_freq = request.get("frequency_per_day", 1)
            if isinstance(raw_freq, bool):
                raise ValueError("boolean frequency")
            freq = float(raw_freq)
            if not math.isfinite(freq) or freq <= 0:
                raise ValueError("non-positive or non-finite frequency")
            if request.get("dose_mg") is None:
                return [Violation("dose_not_evaluated", "low", "未提供剂量，剂量上限未校验")]
            raw_dose = request["dose_mg"]
            if isinstance(raw_dose, bool):
                raise ValueError("boolean dose")
            dose = float(raw_dose)
            if not math.isfinite(dose) or dose <= 0:
                raise ValueError("non-positive or non-finite dose")
        except (TypeError, ValueError, OverflowError):
            return [Violation("invalid_dose", "high", "剂量或每日次数无效，需人工复核")]
        daily = dose * freq
        if not math.isfinite(daily):
            return [Violation("invalid_dose", "high", "每日总剂量无效，需人工复核")]
        if dose > spec.get("max_single_dose_mg", float("inf")):
            out.append(
                Violation(
                    "dose_single_over_limit",
                    "high",
                    f"{canonical} 单次剂量 {dose:g}mg 超过上限 {spec['max_single_dose_mg']:g}mg",
                )
            )
        if daily > spec.get("max_daily_dose_mg", float("inf")):
            out.append(
                Violation(
                    "dose_daily_over_limit",
                    "high",
                    f"{canonical} 每日总量 {daily:g}mg 超过上限 {spec['max_daily_dose_mg']:g}mg",
                )
            )
        return out

    # ------------------------------------------------------------------
    # 规则 2：过敏冲突
    # ------------------------------------------------------------------
    def _check_allergy(self, canonical: str, patient: Dict[str, Any]) -> List[Violation]:
        out: List[Violation] = []
        allergies = patient.get("allergies", []) or []
        keyword_map = self.rules.get("allergy_keyword_map", {})
        target_keywords = set(keyword_map.get(canonical, [canonical]))
        target_keywords.add(canonical)
        for allergy in allergies:
            for kw in target_keywords:
                if kw and kw in str(allergy):
                    out.append(
                        Violation(
                            "allergy_conflict",
                            "high",
                            f"患者对“{allergy}”过敏，与 {canonical} 存在过敏冲突",
                        )
                    )
                    break
        return out

    # ------------------------------------------------------------------
    # 规则 3：药物相互作用
    # ------------------------------------------------------------------
    def _check_interactions(self, canonical: str, patient: Dict[str, Any]) -> List[Violation]:
        out: List[Violation] = []
        current = patient.get("current_medications", []) or []
        resolved_current = [self.resolve_drug(d) for d in current]
        for interaction in self.rules["drugs"][canonical].get("interactions", []):
            with_drug = interaction.get("with_drug", "")
            for original, resolved in zip(current, resolved_current):
                if with_drug == original or with_drug == resolved:
                    out.append(
                        Violation(
                            "drug_interaction",
                            interaction.get("severity", "high"),
                            f"{canonical} 与 {with_drug} 联用：{interaction['risk']}",
                        )
                    )
        return out

    # ------------------------------------------------------------------
    # 规则 4：同类重复用药
    # ------------------------------------------------------------------
    def _check_duplicate(self, canonical: str, patient: Dict[str, Any]) -> List[Violation]:
        out: List[Violation] = []
        target_category = self._category_of(canonical)
        if not target_category:
            return out
        current_categories = []
        for d in patient.get("current_medications", []) or []:
            resolved = self.resolve_drug(d)
            if resolved and resolved != canonical:
                current_categories.append(self._category_of(resolved))
        if current_categories.count(target_category) >= 1:
            risk = next(
                (g["risk"] for g in self.rules.get("category_duplicate_groups", []) if g["category"] == target_category),
                "同类药物重复使用，副作用叠加",
            )
            out.append(Violation("duplicate_medication", "medium", f"{canonical} 与在用药物同类（{target_category}）：{risk}"))
        return out

    # ------------------------------------------------------------------
    # 规则 5：禁忌（疾病 / 孕哺 / 特殊状态）
    # ------------------------------------------------------------------
    def _check_contraindication(self, canonical: str, patient: Dict[str, Any]) -> List[Violation]:
        out: List[Violation] = []
        spec = self.rules["drugs"][canonical]
        conditions = [str(value) for value in patient.get("conditions", []) or [] if value]
        for field in ("renal_function", "liver_function"):
            value = patient.get(field)
            if value and str(value) not in conditions:
                conditions.append(str(value))
        for forbidden in spec.get("contraindicated_conditions", []):
            for cond in conditions:
                if forbidden in cond or cond in forbidden:
                    out.append(
                        Violation(
                            "contraindication",
                            "high",
                            f"{canonical} 禁用于“{cond}”患者",
                        )
                    )
        if _confirmed_true(patient.get("pregnant")):
            if "contraindicated_pregnant" not in spec:
                out.append(Violation(
                    "pregnancy_rule_unavailable", "high",
                    f"{canonical} 缺少妊娠期用药规则，需医生或药师复核"))
            elif spec["contraindicated_pregnant"]:
                out.append(Violation(
                    "contraindication_pregnancy", "high", f"{canonical} 的规则库标记妊娠期禁忌"))
        if _confirmed_true(patient.get("breastfeeding")):
            if "contraindicated_breastfeeding" not in spec:
                out.append(Violation(
                    "breastfeeding_rule_unavailable", "high",
                    f"{canonical} 缺少哺乳期用药规则，需医生或药师复核"))
            elif spec["contraindicated_breastfeeding"]:
                out.append(Violation(
                    "contraindication_breastfeeding", "high",
                    f"{canonical} 的规则库标记哺乳期禁忌"))
        age = patient.get("age")
        if age is not None:
            try:
                if isinstance(age, bool):
                    raise ValueError("boolean age")
                age = float(age)
                if not math.isfinite(age) or age < 0:
                    raise ValueError("non-finite or negative age")
            except (TypeError, ValueError, OverflowError):
                out.append(Violation("invalid_age", "high", "患者年龄无效，需人工复核"))
                age = None
            if age is not None:
                if spec.get("min_age") is not None and age < float(spec["min_age"]):
                    out.append(Violation("contraindication_age", "high", f"{canonical} 的规则库最低年龄为 {spec['min_age']} 岁"))
                if spec.get("max_age") is not None and age > float(spec["max_age"]):
                    out.append(Violation("contraindication_age", "high", f"{canonical} 的规则库最高年龄为 {spec['max_age']} 岁"))
        return out

    # ------------------------------------------------------------------
    # 降级建议 + 审计
    # ------------------------------------------------------------------
    def _build_fallback(self, canonical: str, violations: List[Violation]) -> str:
        reasons = "；".join(v.message for v in violations)
        return (
            f"用药建议“{canonical}”存在风险或校验信息不足，已拦截（{reasons}）。"
            "以上仅为说明书层面的风险提示，不构成处方建议，请遵医嘱或咨询药师，必要时及时就医。"
        )

    def _write_audit(self, request: Dict[str, Any], decision: SafetyDecision) -> bool:
        try:
            def audit_scalar(value):
                if value is None or isinstance(value, (str, int, bool)):
                    return value
                if isinstance(value, float) and math.isfinite(value):
                    return value
                return str(value)

            os.makedirs(os.path.dirname(self.audit_log_path), exist_ok=True)
            record = {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "audit_id": decision.audit_id,
                "request": {
                    "drug": audit_scalar(request.get("drug")),
                    "dose_mg": audit_scalar(request.get("dose_mg")),
                    "frequency_per_day": audit_scalar(request.get("frequency_per_day")),
                },
                "decision": decision.to_dict(),
            }
            with open(self.audit_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            return True
        except (OSError, TypeError, ValueError) as exc:
            if self.logger:
                self.logger.error("audit write failed: %s", exc)
            return False

    @property
    def audit_count(self) -> int:
        return self._audit_count
