"""Privacy barrier — local PII / sensitive health filtering before cloud egress.

Medical edge Agent policy:
  - Identity & contact stay on device (name, phone, ID, address).
  - Exact vital readings & medication schedules are generalized before cloud.
  - Skin image paths / raw OCR blobs never leave the device.
  - Placeholders keep cloud reasoning usable; local post-merge can re-personalize.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class SanitizeResult:
    text: str
    redactions: List[Dict] = field(default_factory=list)
    privacy_hits: int = 0
    blocked_raw_media: bool = False

    @property
    def had_pii(self) -> bool:
        return self.privacy_hits > 0 or self.blocked_raw_media


class PrivacyBarrier:
    """Rule-based local desensitization for medical dialogue / context."""

    # Chinese + common formats
    PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
    ID_RE = re.compile(r"(?<!\d)(\d{17}[\dXx])(?!\d)")
    EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    # Name patterns after common prefixes
    NAME_RE = re.compile(
        r"(?:我叫|我是|姓名[:：\s]*|患者[:：\s]*)([\u4e00-\u9fff]{2,4})"
    )
    ADDRESS_RE = re.compile(
        r"([\u4e00-\u9fff]{2,8}(?:省|市|区|县|镇|街道|路|号楼|室)\S{0,20})"
    )
    # Exact vitals often spoken/typed
    GLUCOSE_RE = re.compile(
        r"(血糖|空腹血糖|餐后血糖)[^\d]{0,6}(\d{1,2}(?:\.\d{1,2})?)\s*(?:mmol|毫摩尔)?",
        re.I,
    )
    BP_RE = re.compile(
        r"(血压)[^\d]{0,6}(\d{2,3})\s*[~/／-]\s*(\d{2,3})",
        re.I,
    )
    HR_RE = re.compile(r"(心率|脉搏)[^\d]{0,6}(\d{2,3})\s*(?:次|/分)?", re.I)
    # Medication with dose
    MED_DOSE_RE = re.compile(
        r"([\u4e00-\u9fff]{2,12}(?:片|胶囊|注射液|缓释片)?)"
        r"[^\d]{0,4}(\d+(?:\.\d+)?)\s*(mg|毫克|g|克|粒|片)"
    )
    MEDIA_PATH_RE = re.compile(
        r"(?:/tmp/|/home/|file://|data:image)[^\s\"']+",
        re.I,
    )
    RAW_BASE64_RE = re.compile(r"data:image/[^;]+;base64,[A-Za-z0-9+/=]{64,}")

    SENSITIVE_MEDICAL_MARKERS = (
        "病历号", "住院号", "身份证", "手机号", "电话", "住址", "家庭地址",
        "医保卡", "病例照片", "检查报告单",
    )

    def __init__(self, generalize_vitals: bool = True, logger=None):
        self.generalize_vitals = generalize_vitals
        self.logger = logger
        self._token_map: Dict[str, str] = {}  # placeholder -> original (device-only)

    def clear_session_map(self):
        self._token_map.clear()

    def assess_privacy_level(self, text: str, intent: str = "", has_media: bool = False) -> str:
        """Return privacy tier: low | medium | high | critical."""
        if not text and not has_media:
            return "low"
        score = 0
        if has_media or self.MEDIA_PATH_RE.search(text or "") or self.RAW_BASE64_RE.search(text or ""):
            return "critical"
        t = text or ""
        if self.ID_RE.search(t) or self.PHONE_RE.search(t):
            score += 3
        if self.NAME_RE.search(t) or self.EMAIL_RE.search(t):
            score += 2
        if self.ADDRESS_RE.search(t):
            score += 2
        if any(m in t for m in self.SENSITIVE_MEDICAL_MARKERS):
            score += 2
        if self.GLUCOSE_RE.search(t) or self.BP_RE.search(t) or self.MED_DOSE_RE.search(t):
            score += 1
        if intent in ("skin_check", "medication", "health_report"):
            score += 1
        if intent == "emergency":
            score += 1
        if score >= 5:
            return "critical"
        if score >= 3:
            return "high"
        if score >= 1:
            return "medium"
        return "low"

    def sanitize(self, text: str, *, allow_generalized_vitals: bool = True) -> SanitizeResult:
        if not text:
            return SanitizeResult(text="")

        out = text
        redactions: List[Dict] = []
        hits = 0
        blocked_media = False

        def _sub(pattern, repl_factory, label, s):
            nonlocal hits

            def _repl(m):
                nonlocal hits
                original = m.group(0)
                placeholder = repl_factory(m)
                self._token_map[placeholder] = original
                hits += 1
                redactions.append({"type": label, "placeholder": placeholder})
                return placeholder

            return pattern.sub(_repl, s)

        if self.RAW_BASE64_RE.search(out) or self.MEDIA_PATH_RE.search(out):
            blocked_media = True
            out = self.RAW_BASE64_RE.sub("[本地图片已隔离]", out)
            out = self.MEDIA_PATH_RE.sub("[本地文件路径已隔离]", out)
            hits += 1
            redactions.append({"type": "media", "placeholder": "[本地媒体已隔离]"})

        out = _sub(self.ID_RE, lambda m: "[身份证号]", "id_card", out)
        out = _sub(self.PHONE_RE, lambda m: "[手机号]", "phone", out)
        out = _sub(self.EMAIL_RE, lambda m: "[邮箱]", "email", out)
        out = _sub(self.NAME_RE, lambda m: m.group(0).replace(m.group(1), "[姓名]"), "name", out)
        out = _sub(self.ADDRESS_RE, lambda m: "[住址]", "address", out)

        if self.generalize_vitals and allow_generalized_vitals:
            def _glu(m):
                try:
                    v = float(m.group(2))
                except Exception:
                    return f"{m.group(1)}[血糖读数]"
                if v < 3.9:
                    band = "偏低区间"
                elif v <= 7.0:
                    band = "大致正常区间"
                else:
                    band = "偏高区间"
                return f"{m.group(1)}（{band}）"

            def _bp(m):
                try:
                    sys_v, dia_v = int(m.group(2)), int(m.group(3))
                except Exception:
                    return "血压（读数已脱敏）"
                if sys_v >= 140 or dia_v >= 90:
                    band = "偏高区间"
                elif sys_v < 90 or dia_v < 60:
                    band = "偏低区间"
                else:
                    band = "大致正常区间"
                return f"血压（{band}）"

            def _hr(m):
                try:
                    v = int(m.group(2))
                except Exception:
                    return f"{m.group(1)}（读数已脱敏）"
                if v > 100:
                    band = "偏快"
                elif v < 60:
                    band = "偏慢"
                else:
                    band = "大致正常"
                return f"{m.group(1)}（{band}）"

            n_before = len(redactions)
            out2 = self.GLUCOSE_RE.sub(_glu, out)
            out2 = self.BP_RE.sub(_bp, out2)
            out2 = self.HR_RE.sub(_hr, out2)
            if out2 != out:
                hits += 1
                redactions.append({"type": "vital_generalized", "placeholder": "[体征区间]"})
                out = out2

            def _med(m):
                return f"[药物A]（剂量已脱敏）"

            out3 = self.MED_DOSE_RE.sub(_med, out)
            if out3 != out:
                hits += 1
                redactions.append({"type": "medication_dose", "placeholder": "[药物剂量]"})
                out = out3

        return SanitizeResult(
            text=out,
            redactions=redactions,
            privacy_hits=hits,
            blocked_raw_media=blocked_media,
        )

    def sanitize_messages(self, messages: List[Dict]) -> Tuple[List[Dict], SanitizeResult]:
        """Sanitize a chat message list for cloud egress; keep roles intact."""
        total = SanitizeResult(text="")
        out_msgs = []
        for m in messages:
            role = m.get("role", "user")
            content = m.get("content", "")
            if isinstance(content, list):
                # Multimodal — strip image parts entirely for cloud text path
                texts = []
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text":
                        texts.append(part.get("text", ""))
                    elif isinstance(part, dict) and part.get("type") == "image_url":
                        total.blocked_raw_media = True
                        total.privacy_hits += 1
                        texts.append("[本地皮肤图像已隔离，仅保留文字观察描述]")
                content = "\n".join(texts)
            sr = self.sanitize(str(content))
            total.privacy_hits += sr.privacy_hits
            total.redactions.extend(sr.redactions)
            total.blocked_raw_media = total.blocked_raw_media or sr.blocked_raw_media
            out_msgs.append({"role": role, "content": sr.text})
        total.text = ""  # aggregate only
        return out_msgs, total

    def restore_locally(self, text: str) -> str:
        """Optional: map placeholders back using device-only token map."""
        out = text or ""
        for ph, original in self._token_map.items():
            # Never restore ID/phone into spoken cloud answers by default —
            # only restore display names if explicitly needed.
            if ph in ("[身份证号]", "[手机号]", "[邮箱]", "[住址]"):
                continue
            out = out.replace(ph, original)
        return out
