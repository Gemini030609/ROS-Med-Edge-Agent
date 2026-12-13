"""Confidence-gated disclosure for medical edge Agent TTS / display.

Low multi-source RAG confidence → shorter speech, explicit "for reference only",
and optional source breadcrumbs on the text channel.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple


_DISCLAIMER_LOW = "以下内容仅供参考，不能替代专业医疗意见。"
_DISCLAIMER_MED = "仅供健康参考。"


def _first_sentences(text: str, max_sentences: int = 2, max_chars: int = 120) -> str:
    parts = re.split(r"(?<=[。！？；\n])", text.strip())
    kept: List[str] = []
    total = 0
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if len(kept) >= max_sentences or total + len(p) > max_chars:
            break
        kept.append(p)
        total += len(p)
    return "".join(kept) if kept else text[:max_chars].strip()


def _source_hint(sources: Optional[List[Dict]]) -> str:
    if not sources:
        return ""
    names = []
    for s in sources[:2]:
        name = s.get("filename") or s.get("category") or s.get("title")
        if name and name not in names:
            names.append(str(name))
    if not names:
        return f"依据{min(len(sources), 3)}条知识库条目。"
    return "参考：" + "、".join(names) + "。"


def apply_confidence_gate(
    response_text: str,
    confidence_info: Optional[Dict[str, Any]] = None,
    sources: Optional[List[Dict]] = None,
    language: str = "zh",
) -> Tuple[str, str, Dict[str, Any]]:
    """Return (tts_text, display_text, meta).

    display_text keeps fuller content + source line; tts_text is speech-safe.
    """
    text = (response_text or "").strip()
    info = confidence_info or {}
    level = str(info.get("confidence", "low")).lower()
    score = float(info.get("confidence_score", 0.0) or 0.0)
    hint = _source_hint(sources)

    meta = {
        "confidence": level,
        "confidence_score": score,
        "gated": False,
        "disclaimer": "",
        "source_hint": hint,
    }

    if not text:
        return "", "", meta

    if level == "high" and score >= 0.7:
        display = text if not hint else f"{text}\n\n（{hint}）"
        return text, display, meta

    if level == "medium":
        meta["gated"] = True
        meta["disclaimer"] = _DISCLAIMER_MED
        tts = f"{_DISCLAIMER_MED}{_first_sentences(text, max_sentences=3, max_chars=180)}"
        display = f"{_DISCLAIMER_MED}\n{text}"
        if hint:
            display = f"{display}\n\n（{hint}）"
        return tts, display, meta

    # low / unknown
    meta["gated"] = True
    meta["disclaimer"] = _DISCLAIMER_LOW
    short = _first_sentences(text, max_sentences=2, max_chars=100)
    tts = f"{_DISCLAIMER_LOW}{short}"
    if hint:
        tts = f"{tts}{hint}"
    display = f"{_DISCLAIMER_LOW}\n{text}"
    if hint:
        display = f"{display}\n\n（{hint}）"
    return tts, display, meta


def split_spoken_detail(response_text: str, gated_tts: str,
                        confidence_info: Optional[Dict[str, Any]] = None
                        ) -> Tuple[str, str]:
    """Keep the safety preface in the first playback and defer extra text."""
    text = (response_text or "").strip()
    level = str((confidence_info or {}).get("confidence", "low")).lower()
    if not text or not gated_tts:
        return gated_tts, ""
    if level == "medium":
        spoken_answer = _first_sentences(text, max_sentences=3, max_chars=180)
        first = gated_tts
    elif level == "high" and float((confidence_info or {}).get(
            "confidence_score", 0.0) or 0.0) >= 0.7:
        spoken_answer = _first_sentences(text, max_sentences=2, max_chars=120)
        first = spoken_answer
    else:
        spoken_answer = _first_sentences(text, max_sentences=2, max_chars=100)
        first = gated_tts
    remaining = (text[len(spoken_answer):].strip()
                 if text.startswith(spoken_answer) else "")
    if remaining:
        remaining = "下面是详细内容。" + remaining
    return first, remaining
