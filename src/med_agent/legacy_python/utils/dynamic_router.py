"""Dynamic routing for medical edge Agent.

Routes each turn to local or cloud based on:
  1) semantic complexity (intent + reasoning cues)
  2) privacy level (PII / media / health identifiers)
  3) network elasticity (hard override → full local on weak/offline)

Scene examples (this product):
  - local: 用药提醒、查本地体征库、简单饮食问答、皮肤抓拍编排
  - cloud (after sanitize): 多日血糖叙事总结、健康周报润色、复杂对照推理
  - never raw-cloud: 身份证/手机号原文、皮肤原图、未脱敏药量+姓名
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class RouteDecision:
    target: str  # local | cloud
    reason: str
    complexity: str  # simple | medium | complex
    complexity_score: float
    privacy_level: str
    network_quality: str
    require_sanitize: bool
    allow_cloud: bool
    force_local: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": self.target,
            "reason": self.reason,
            "complexity": self.complexity,
            "complexity_score": self.complexity_score,
            "privacy_level": self.privacy_level,
            "network_quality": self.network_quality,
            "require_sanitize": self.require_sanitize,
            "allow_cloud": self.allow_cloud,
            "force_local": self.force_local,
        }


class DynamicRouter:
    """Complexity + privacy + network → execution target."""

    LOCAL_INTENTS = {
        "reminder_set", "emergency", "skin_check",  # skin capture stays local pipeline
    }
    # Prefer local tools; LLM may still run local for brief confirmations
    LOCAL_PREFER_INTENTS = {
        "vital_signs", "medication", "diet_advice",
    }
    CLOUD_CANDIDATE_INTENTS = {
        "health_report", "general_chat",
    }

    COMPLEX_CUES = [
        r"总结", r"周报", r"月报", r"对比分析", r"综合分析", r"写一份",
        r"整理.*记录", r"趋势", r"对照", r"评估.*方案", r"详细解释",
        r"为什么", r"如何制定", r"多日", r"近.*天.*分析",
    ]
    SIMPLE_CUES = [
        r"提醒", r"几点", r"定个", r"查一下.*(血压|血糖|心率)",
        r"吃了吗", r"开机", r"现在几点",
    ]

    def __init__(self, privacy_barrier, logger=None):
        self.privacy = privacy_barrier
        self.logger = logger

    def score_complexity(self, user_text: str, intent: str, actions: Optional[List] = None) -> tuple:
        text = user_text or ""
        score = 0.0
        actions = actions or []

        if intent in self.LOCAL_INTENTS:
            score += 0.0
        elif intent in self.LOCAL_PREFER_INTENTS:
            score += 0.35
        elif intent in self.CLOUD_CANDIDATE_INTENTS:
            score += 0.45
        else:
            score += 0.3

        if len(text) > 80:
            score += 0.2
        if len(text) > 160:
            score += 0.15
        if len(actions) >= 2:
            score += 0.2
        if any(re.search(p, text) for p in self.COMPLEX_CUES):
            score += 0.35
        if any(re.search(p, text) for p in self.SIMPLE_CUES):
            score -= 0.25

        # Multi-hop reasoning language
        if re.search(r"如果|假如|一方面|另一方面|结合.*和", text):
            score += 0.15

        score = max(0.0, min(1.0, score))
        if score < 0.35:
            level = "simple"
        elif score < 0.65:
            level = "medium"
        else:
            level = "complex"
        return level, round(score, 3)

    def route(
        self,
        user_text: str,
        intent: str = "general_chat",
        actions: Optional[List] = None,
        network_quality: str = "good",
        has_media: bool = False,
        context_text: str = "",
    ) -> RouteDecision:
        complexity, cscore = self.score_complexity(user_text, intent, actions)
        blob = f"{user_text}\n{context_text}"
        privacy_level = self.privacy.assess_privacy_level(
            blob, intent=intent, has_media=has_media)

        force_local = network_quality in ("weak", "offline")
        allow_cloud = network_quality in ("excellent", "good")

        # Privacy hard rules
        if privacy_level == "critical":
            return RouteDecision(
                target="local",
                reason="隐私critical：含身份/媒体，强制本地",
                complexity=complexity,
                complexity_score=cscore,
                privacy_level=privacy_level,
                network_quality=network_quality,
                require_sanitize=False,
                allow_cloud=False,
                force_local=True,
            )

        if force_local:
            return RouteDecision(
                target="local",
                reason=f"弱网弹性：network={network_quality}，全本地保障可用",
                complexity=complexity,
                complexity_score=cscore,
                privacy_level=privacy_level,
                network_quality=network_quality,
                require_sanitize=False,
                allow_cloud=False,
                force_local=True,
            )

        # Simple / tool-local intents stay on device
        if intent in self.LOCAL_INTENTS or complexity == "simple":
            return RouteDecision(
                target="local",
                reason=f"简单/本地意图 intent={intent} complexity={complexity}",
                complexity=complexity,
                complexity_score=cscore,
                privacy_level=privacy_level,
                network_quality=network_quality,
                require_sanitize=False,
                allow_cloud=allow_cloud,
                force_local=False,
            )

        # Complex reasoning may go cloud if privacy permits (with sanitize)
        if complexity == "complex" and allow_cloud and privacy_level in ("low", "medium", "high"):
            return RouteDecision(
                target="cloud",
                reason="复杂推理且网络可用；上云前脱敏",
                complexity=complexity,
                complexity_score=cscore,
                privacy_level=privacy_level,
                network_quality=network_quality,
                require_sanitize=True,
                allow_cloud=True,
                force_local=False,
            )

        # Medium: local preferred; cloud only if low privacy and excellent net
        if complexity == "medium" and allow_cloud and privacy_level == "low" and network_quality == "excellent":
            return RouteDecision(
                target="cloud",
                reason="中等复杂度+低隐私+优网，可选云端",
                complexity=complexity,
                complexity_score=cscore,
                privacy_level=privacy_level,
                network_quality=network_quality,
                require_sanitize=True,
                allow_cloud=True,
                force_local=False,
            )

        return RouteDecision(
            target="local",
            reason=f"默认端侧执行 intent={intent} privacy={privacy_level}",
            complexity=complexity,
            complexity_score=cscore,
            privacy_level=privacy_level,
            network_quality=network_quality,
            require_sanitize=False,
            allow_cloud=allow_cloud,
            force_local=False,
        )
