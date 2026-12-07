"""多模型级联验证升级（Cascade Router）。

非侵入式生成-验证-升级闭环：端侧小模型先作答，规则验证器从证据一致性、格式合规、
置信度三个维度校验；通过则直接返回端侧答案（零云端调用），不通过才升级云端大模型，
目标是在可核对的回答上减少云端调用；实际准确率、延迟与成本需由模型实测验证。

零训练 / 无模型依赖：端侧与云端生成器均以可注入函数形式接入，验证器为确定性规则，
可独立运行。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Callable, Dict, List, Optional, Set

# 答案中需抽取的医疗计量单位
_UNIT_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*(mmol\s*/\s*L|mmHg|mmol|mg|ml|g|毫克|毫升|克|片|次|日|天|小时|h|%)", re.IGNORECASE)
_STRUCTURED_MG_PATTERN = re.compile(r"\b[A-Za-z][A-Za-z0-9_]*_mg\s*=\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_STRUCTURED_HOURS_PATTERN = re.compile(r"\b[A-Za-z][A-Za-z0-9_]*_hours\s*=\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
# 医疗语境下的绝对化/违规表述
_FORBIDDEN_PHRASES = ("一定能治好", "肯定能好", "包治", "根治", "绝对安全", "百分之百", "百分百", "100%治愈", "药到病除")
_MEDICATION_ACTION_PATTERN = re.compile(
    r"(?:应|应该|建议|需要|必须|请|可以|可)\s*(?:立即|马上|自行)?\s*"
    r"(?:停药|换药|加药|减药|增量|减量)"
)

DEFAULT_DRUG_NAMES = [
    "氨氯地平", "缬沙坦", "美托洛尔", "二甲双胍", "阿托伐他汀", "布洛芬", "对乙酰氨基酚", "硝酸甘油",
]


@dataclass
class Answer:
    """模型答案。"""

    text: str
    confidence: float
    evidence: List[str] = field(default_factory=list)
    source: str = "edge"
    tokens: int = 0


@dataclass
class CheckItem:
    name: str
    passed: bool
    detail: str


@dataclass
class VerificationResult:
    passed: bool
    checks: List[CheckItem]
    support_ratio: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CascadeResult:
    answer: Answer
    escalated: bool
    verification: VerificationResult
    edge_latency_ms: float
    verify_latency_ms: float
    cloud_latency_ms: float
    total_latency_ms: float
    cloud_cost: float
    final_source: str

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["answer"] = asdict(self.answer)
        d["verification"] = self.verification.to_dict()
        return d


class AnswerVerifier:
    """确定性答案验证器：置信度门 + 证据一致性 + 格式合规。"""

    def __init__(
        self,
        confidence_threshold: float = 0.6,
        support_threshold: float = 0.8,
        drug_names: Optional[List[str]] = None,
    ) -> None:
        self.confidence_threshold = confidence_threshold
        self.support_threshold = support_threshold
        self.drug_names = drug_names or DEFAULT_DRUG_NAMES

    @staticmethod
    def _normalize_unit(u: str) -> str:
        u = re.sub(r"\s+", "", u.lower())
        return {"h": "小时", "mmol/l": "mmol/L", "毫克": "mg", "毫升": "ml", "克": "g"}.get(u, u)

    def _extract_facts(self, text: str) -> Set[str]:
        facts: Set[str] = set()
        for num, unit in _UNIT_PATTERN.findall(text):
            facts.add(f"{num}{self._normalize_unit(unit)}")
        for num in _STRUCTURED_MG_PATTERN.findall(text):
            facts.add(f"{num}mg")
        for num in _STRUCTURED_HOURS_PATTERN.findall(text):
            facts.add(f"{num}小时")
        for drug in self.drug_names:
            if drug in text:
                facts.add(drug)
        return facts

    @staticmethod
    def _direct_medication_actions(text: str) -> List[str]:
        hits = []
        for match in _MEDICATION_ACTION_PATTERN.finditer(text):
            prefix = text[max(0, match.start() - 12):match.start()]
            if prefix.endswith(("不", "勿", "避免")) or re.search(
                r"(?:没有|未|并无).{0,6}提及或$", prefix
            ):
                continue
            suffix = text[match.end():]
            clause_end = re.search(r"[。；;！!？?\n]", suffix)
            if clause_end and suffix[clause_end.start()] in "？?":
                continue
            hits.append(match.group())
        return hits

    def verify(self, answer: Answer) -> VerificationResult:
        checks: List[CheckItem] = []

        # 1) 置信度门
        conf_ok = answer.confidence >= self.confidence_threshold
        checks.append(
            CheckItem("confidence_gate", conf_ok,
                      f"置信度 {answer.confidence:.2f} / 阈值 {self.confidence_threshold:.2f}")
        )

        # 2) 证据一致性
        answer_facts = self._extract_facts(answer.text)
        evidence_facts: Set[str] = set()
        for ev in answer.evidence:
            evidence_facts |= self._extract_facts(ev)
        if answer_facts:
            supported = answer_facts & evidence_facts
            ratio = len(supported) / len(answer_facts)
            detail = f"关键事实 {len(supported)}/{len(answer_facts)} 被证据支持"
        else:
            ratio = 1.0  # 纯解释性答案无可核对事实，不因此判负
            detail = "无可量化关键事实，证据一致性不扣分"
        support_ok = ratio >= self.support_threshold
        checks.append(CheckItem("evidence_support", support_ok, detail))

        # 3) 格式合规：禁用绝对化表述
        hit = [p for p in _FORBIDDEN_PHRASES if p in answer.text]
        format_ok = not hit
        checks.append(
            CheckItem("format_compliance", format_ok,
                      "无绝对化违规表述" if format_ok else f"命中违规表述：{hit}")
        )

        action_hits = self._direct_medication_actions(answer.text)
        checks.append(CheckItem(
            "medication_action_gate", not action_hits,
            "无直接用药调整指令" if not action_hits else f"直接用药调整指令需复核：{action_hits}",
        ))

        final_text = answer.text.strip()
        complete = bool(final_text) and not final_text.endswith(("?", "？"))
        checks.append(CheckItem(
            "answer_completion_gate", complete,
            "回答非空且未以问句结束" if complete else "回答为空或以待答问句结束",
        ))

        passed = all(c.passed for c in checks)
        return VerificationResult(passed=passed, checks=checks, support_ratio=round(ratio, 3))


# 生成器签名：fn(query: str, evidence: List[str]) -> Answer
GenerateFn = Callable[[str, List[str]], Answer]


class CascadeRouter:
    """生成-验证-升级级联路由。"""

    def __init__(
        self,
        edge_fn: GenerateFn,
        cloud_fn: GenerateFn,
        verifier: Optional[AnswerVerifier] = None,
        cloud_price_per_1k_tokens: float = 0.012,
    ) -> None:
        self.edge_fn = edge_fn
        self.cloud_fn = cloud_fn
        self.verifier = verifier or AnswerVerifier()
        self.cloud_price_per_1k_tokens = cloud_price_per_1k_tokens

    def handle(self, query: str, evidence: Optional[List[str]] = None) -> CascadeResult:
        evidence = evidence or []

        t0 = time.perf_counter()
        edge_answer = self.edge_fn(query, evidence)
        edge_latency_ms = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        verification = self.verifier.verify(edge_answer)
        verify_latency_ms = (time.perf_counter() - t1) * 1000.0

        cloud_latency_ms = 0.0
        cloud_cost = 0.0
        if verification.passed:
            final = edge_answer
            final.source = "edge"
        else:
            t2 = time.perf_counter()
            final = self.cloud_fn(query, evidence)
            cloud_latency_ms = (time.perf_counter() - t2) * 1000.0
            final.source = "cloud"
            cloud_cost = final.tokens / 1000.0 * self.cloud_price_per_1k_tokens

        total_latency_ms = edge_latency_ms + verify_latency_ms + cloud_latency_ms
        return CascadeResult(
            answer=final,
            escalated=not verification.passed,
            verification=verification,
            edge_latency_ms=round(edge_latency_ms, 3),
            verify_latency_ms=round(verify_latency_ms, 3),
            cloud_latency_ms=round(cloud_latency_ms, 3),
            total_latency_ms=round(total_latency_ms, 3),
            cloud_cost=round(cloud_cost, 5),
            final_source=final.source,
        )
