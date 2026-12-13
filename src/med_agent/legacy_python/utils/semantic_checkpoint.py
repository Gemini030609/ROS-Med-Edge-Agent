"""Rule-based semantic checkpoint for edge↔cloud handoff (no LLM).

Extracts intent, generalized entities, tool progress, and risk flags from
task state so cloud/resume prompts carry structured memory beyond raw tokens.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional


_INTENT_TOPIC = {
    "health_report": "健康报告解读",
    "reminder_set": "用药/复诊提醒",
    "emergency": "紧急求助",
    "skin_check": "皮肤观察",
    "general_chat": "一般咨询",
    "medication": "用药咨询",
    "vitals": "体征监测",
}

_RISK_WORDS = ("胸痛", "昏迷", "呼吸困难", "大出血", "自杀", "急救", "120", "晕倒", "剧烈")
_VITAL_HINTS = (
    ("血糖", re.compile(r"血糖[^\d]{0,8}(\d{1,2}(?:\.\d)?)", re.I)),
    ("血压", re.compile(r"血压[^\d]{0,8}(\d{2,3})\s*[~/／-]\s*(\d{2,3})", re.I)),
    ("心率", re.compile(r"(?:心率|脉搏)[^\d]{0,8}(\d{2,3})", re.I)),
)


def _generalize_vital(label: str, match: re.Match) -> str:
    if label == "血糖":
        try:
            v = float(match.group(1))
            band = "偏高" if v >= 7.0 else ("偏低" if v < 3.9 else "大致正常")
            return f"血糖趋势:{band}"
        except (TypeError, ValueError):
            return "血糖:已提及"
    if label == "血压":
        try:
            sys_v = int(match.group(1))
            band = "偏高" if sys_v >= 140 else ("偏低" if sys_v < 90 else "大致正常")
            return f"血压趋势:{band}"
        except (TypeError, ValueError):
            return "血压:已提及"
    if label == "心率":
        try:
            hr = int(match.group(1))
            band = "偏快" if hr > 100 else ("偏慢" if hr < 60 else "大致正常")
            return f"心率趋势:{band}"
        except (TypeError, ValueError):
            return "心率:已提及"
    return label


def build_semantic_checkpoint(
    *,
    intent: str = "",
    user_text: str = "",
    partial_response: str = "",
    step_status: Optional[List[Dict]] = None,
    route: Optional[Dict] = None,
    saga_phase: str = "",
    sanitize_text: Optional[Any] = None,
) -> Dict[str, Any]:
    """Build a compact, cloud-safe semantic memory snapshot."""
    text = user_text or ""
    if sanitize_text and text:
        try:
            text = sanitize_text(text).text if hasattr(sanitize_text, "text") else sanitize_text(text)
        except Exception:
            pass

    entities: List[str] = []
    for label, pat in _VITAL_HINTS:
        m = pat.search(text)
        if m:
            entities.append(_generalize_vital(label, m))

    steps = step_status or []
    done = sum(1 for s in steps if s.get("status") == "done")
    total = len(steps)
    tool_summary = f"工具进度 {done}/{total}" if total else "无工具步骤"

    open_q: List[str] = []
    if "?" in text or "？" in text:
        snippet = text.strip()[:80]
        open_q.append(f"用户提问: {snippet}")

    risk_flags = [w for w in _RISK_WORDS if w in (user_text or "")]
    partial_tail = (partial_response or "")[-160:].strip()
    if partial_tail and len(partial_tail) > 20:
        partial_summary = f"已生成要点: …{partial_tail[-100:]}"
    else:
        partial_summary = partial_tail or ""

    return {
        "intent": intent,
        "topic": _INTENT_TOPIC.get(intent, intent or "对话"),
        "entities_generalized": entities[:6],
        "tool_summary": tool_summary,
        "open_questions": open_q[:3],
        "risk_flags": risk_flags[:4],
        "partial_summary": partial_summary[:200],
        "execution_target": (route or {}).get("target"),
        "saga_phase": saga_phase,
    }
