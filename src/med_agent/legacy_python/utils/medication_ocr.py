"""Medication OCR — recognize drug names from pill/package photos.

Uses tesseract CLI (lightweight, ~20MB, Chinese+English).
"""

import os
import re
import subprocess

from utils.cascade_router import Answer, AnswerVerifier

# Common Chinese medication name patterns
MED_PATTERNS = [
    # Common chronic disease medications
    r'(氨氯地平|硝苯地平|二甲双胍|格列美脲|阿卡波糖|胰岛素|氯沙坦|缬沙坦|'
    r'厄贝沙坦|阿托伐他汀|瑞舒伐他汀|辛伐他汀|阿司匹林|氯吡格雷|华法林|'
    r'布洛芬|对乙酰氨基酚|头孢|阿莫西林|左氧氟沙星|奥美拉唑|'
    r'格列齐特|瑞格列奈|吡格列酮|达格列净|'
    r'罗格列酮|沙格列汀|西格列汀|利拉鲁肽|'
    r'奥氮平|舍曲林|艾司西酞普兰|阿普唑仑)',
    # Common Chinese OTC medications
    r'(感冒灵|感康|白加黑|快克|康泰克|三九感冒灵|感[^\s]{1,4}灵|'
    r'板蓝根|双黄连|连花清瘟|蒲地蓝|蓝芩|'
    r'西瓜霜|草珊瑚|金嗓子|健胃消食|'
    r'云南白药|藿香正气|六味地黄|逍遥丸|'
    r'阿胶|乌鸡白凤|小柴胡|银翘|桑菊|'
    r'麝香壮骨|万通筋骨|正红花油|风油精|'
    r'安神补脑|补中益气|归脾|八珍|'
    r'牛黄|黄连|穿心莲|金银花|菊花)',
    # Generic: drug name + form
    r'(盐酸|硫酸|甲磺酸|苯磺酸|马来酸|酒石酸)?[a-zA-Z一-鿿]{2,10}'
    r'(片|胶囊|颗粒|冲剂|缓释|肠溶|分散|口服液|糖浆|丸|膏|口服|滴丸)',

    r'\d+\s*mg',
    r'每[日次天]\s*\d\s*[次粒片袋]',
    r'一次\s*\d\s*[粒片]',
    r'用法用量[：:]\s*[^\n]+',
    r'(国药准字|OTC|Rx)\S*',
]


def ocr_image(image_path: str, lang: str = "chi_sim+eng") -> str:
    """Run tesseract OCR on an image, returning recognized text.
    Tries multiple PSM modes and returns the best result.
    """
    if not os.path.exists(image_path):
        return "[图片不存在]"

    # Try multiple PSM modes for pill packages: 3=auto, 6=block, 11=sparse
    best_text = ""
    for psm in (3, 6, 11):
        try:
            result = subprocess.run(
                ["tesseract", image_path, "stdout", "-l", lang,
                 "--psm", str(psm)],
                capture_output=True, text=True, timeout=15,
            )
            if result.returncode == 0:
                text = result.stdout.strip()
                if len(text) > len(best_text):
                    best_text = text
        except FileNotFoundError:
            return "[tesseract 未安装。请运行: sudo apt install tesseract-ocr tesseract-ocr-chi-sim]"
        except subprocess.TimeoutExpired:
            continue
        except Exception:
            continue

    return best_text if best_text else "[OCR未能识别文字]"


def extract_medication_name(text: str) -> str:
    """Extract medication name from OCR text."""
    # The remaining patterns describe dosage, directions and approval numbers;
    # none of them identifies a drug.
    for pattern in MED_PATTERNS[:3]:
        match = re.search(pattern, text)
        if match:
            return match.group(0)
    return ""


def identify_medication(image_path: str, rag=None) -> dict:
    """Full pipeline: OCR → extract drug name → search RAG.

    Returns {"ocr_text", "drug_name", "rag_info", "recommendation"}
    """
    ocr_text = ocr_image(image_path)

    drug_name = extract_medication_name(ocr_text)

    rag_info = ""
    if rag and drug_name:
        try:
            rag_info = rag.get_context_string(drug_name + " 用法用量", top_k=2)
        except Exception:
            rag_info = ""

    if drug_name and rag_info:
        recommendation = (
            f"识别到药品：{drug_name}。"
            f"根据知识库：{rag_info[:250]}"
        )
    elif drug_name:
        recommendation = (
            f"识别到药品：{drug_name}。"
            f"知识库中暂无该药品的详细说明书，建议核对药盒上的用法用量。"
        )
    else:
        recommendation = (
            "未能从照片中清楚识别药品信息。请确保药盒正面文字清晰、"
            "光线充足后重新拍照。"
        )

    return {
        "ocr_text": ocr_text[:500],
        "drug_name": drug_name or "未能识别",
        "rag_info": rag_info[:800] if rag_info else "未找到",
        "recommendation": recommendation,
    }


_REGIMEN_PATTERN = re.compile(
    r"(?:每天|每日|每次|一次|睡前|饭后).{0,12}(?:服用|口服|吃|片|粒|mg|毫克|克)"
)


def safe_medication_ocr_reply(response: str, ocr_result: dict) -> str:
    """Only speak an OCR answer whose concrete facts have local text support."""
    drug = ocr_result.get("drug_name", "未能识别")
    fallback = (
        f"照片中疑似识别到{drug}。请核对药盒和说明书，并向医生或药师确认用法用量。"
        if drug and drug != "未能识别" else
        "未能清楚识别药品，请调整光线和位置后重新拍照。"
    )
    if not response or drug == "未能识别":
        return fallback
    evidence = [ocr_result.get("ocr_text", ""), ocr_result.get("rag_info", "")]
    verifier = AnswerVerifier(drug_names=[drug])
    checks = verifier.verify(Answer(text=response, confidence=1.0, evidence=evidence)).checks
    if _REGIMEN_PATTERN.search(response) or any(
        not check.passed for check in checks if check.name != "confidence_gate"
    ):
        return fallback
    return response
