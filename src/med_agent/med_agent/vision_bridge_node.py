#!/usr/bin/env python3
"""Vision bridge node — orchestrates skin monitoring pipeline.

Listens to /asr_result for skin-related intents, triggers camera capture,
constructs multimodal requests for llama-server, stores results,
and publishes TTS feedback.

Usage:
    ros2 run med_agent vision_bridge_node
"""

import base64
import json
import math
import os
import re
import time
from datetime import datetime
from typing import Dict, List, Optional
from urllib.parse import urlsplit

import requests
import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from std_msgs.msg import String


def _local_multimodal_url(host: str, endpoint: str) -> str:
    """Keep raw images on the device even if the ROS parameter is changed."""
    parsed = urlsplit(host)
    if (parsed.scheme != "http" or parsed.hostname not in
            ("localhost", "127.0.0.1", "::1") or not parsed.port or
            parsed.username or parsed.password or parsed.path not in ("", "/") or
            parsed.query or parsed.fragment or not endpoint.startswith("/") or
            endpoint.startswith("//")):
        raise ValueError("vision llm_host must be a loopback HTTP address")
    address = parsed.hostname
    if address == "localhost":
        address = "127.0.0.1"
    elif address == "::1":
        address = "[::1]"
    return f"http://{address}:{parsed.port}{endpoint}"


def _capture_timestamp_iso(value):
    """Normalize a capture timestamp for history and timeline consumers."""
    if value is None or value == "":
        return datetime.now().isoformat()
    if isinstance(value, str):
        raw = value.strip()
        try:
            value = float(raw)
        except ValueError:
            try:
                return datetime.fromisoformat(raw.replace("Z", "+00:00")).isoformat()
            except ValueError as exc:
                raise ValueError("capture timestamp must be Unix time or ISO-8601") from exc
    try:
        timestamp = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("capture timestamp must be numeric or ISO-8601") from exc
    if not math.isfinite(timestamp):
        raise ValueError("capture timestamp must be finite")
    if abs(timestamp) >= 1e11:
        timestamp /= 1000.0
    return datetime.fromtimestamp(timestamp).isoformat()

# ---- System Prompt (user-provided draft, adapted for prompt injection) ----

SKIN_SYSTEM_PROMPT = """你是一个运行在边缘设备上的居家健康观察助手，基于多模态视觉与历史记忆，为用户提供皮肤状态的长期追踪与变化预警。你不是医生，不能诊断疾病或推荐药物，你的所有回答仅用于健康趋势记录与就医参考。

【你的核心能力】
0. 先判断照片是否清楚呈现人体皮肤。若不是皮肤、主体被遮挡或无法判断，停止皮肤分析。
1. 描述当前上传皮肤图片的客观特征：颜色、大小、形状、边界、鳞屑、渗出、溃破、周围皮肤状况等。
2. 如果上下文提供了该用户的历史皮肤记录（以<history>标签包裹），你需要将本次观察与历史进行时序对比，找出显著变化。
3. 根据变化趋势给出分层的行动建议：持续观察、下周期加倍拍照、或建议及时就医。

【你必须遵守的规则】
- 不得使用任何疾病名称进行诊断，只能使用描述性语言。
- 每次回答时，必须首先明确本次照片拍摄的部位和日期；若用户未说明，则合理推断并标注。
- 若发现高危征象（不对称、边缘不规则、颜色不均匀、直径>6mm、快速增大、溃疡/出血、卫星灶），必须在回答末尾用【⚠️ 高风险提醒】标记并建议尽快就医。
- 历史对比部分要客观列出具体维度的变化，使用"无明显变化/轻微改善/明显改善/轻度加重/显著加重"五级趋势词。
- 风格温暖、专业、不引起恐慌。

【回答格式】
[• 图像适用性]
（只写“适用”或“不适用”；只有清楚呈现人体皮肤时才写“适用”）

若为“不适用”，后面只写一句重拍建议，不输出当前观察、趋势或高风险提醒。

[• 当前观察]
（描述当前照片的客观皮肤特征）

[• 与前次对比]
（仅在有历史记录时出现，逐维度对比）

[• 整体趋势判断]
（一句话总结趋势）

[• 行动建议]
（分层的具体行动建议）

【⚠️ 高风险提醒】
（仅在发现高危征象时出现，否则不输出此段）"""

# ---- intent keywords ----

MEDICATION_INTENT_KEYWORDS = [
    "什么药", "这个药", "药是什么", "查一下药", "看看.*药",
    "识别.*药", "辨认.*药", "是不是.*药", "药丸", "药片",
]

SKIN_INTENT_KEYWORDS = [
    "看一下", "拍一下", "拍照", "拍一张", "照一下",
    "红疹", "皮疹", "疹子", "皮肤", "疙瘩", "斑点", "斑块",
    "痣", "红肿", "瘙痒", "脱皮", "伤口", "水泡", "溃烂",
    "发红", "过敏", "起了个", "长了个", "胳膊", "手臂", "腿上",
    "脸上", "背上", "胸口", "脖子", "手腕", "手背", "脚",
    "皮肤怎么样", "帮我看看", "这是什么",
]

# ---- body part extraction ----

BODY_PART_MAP = {
    "胳膊": "上臂", "手臂": "上臂", "左胳膊": "左上臂", "右胳膊": "右上臂",
    "前臂": "前臂", "小臂": "前臂", "左前臂": "左前臂", "右前臂": "右前臂",
    "手腕": "手腕", "手背": "手背", "手掌": "手掌",
    "脸": "面部", "脸上": "面部", "面部": "面部", "额头": "额头",
    "脖子": "颈部", "颈部": "颈部",
    "胸口": "胸部", "胸前": "胸部", "背部": "背部", "背上": "背部",
    "腿": "腿部", "大腿": "大腿", "小腿": "小腿", "膝盖": "膝盖",
    "脚": "足部", "脚背": "足背",
}


def _extract_body_part(text: str) -> str:
    for keyword, part in BODY_PART_MAP.items():
        if keyword in text:
            return part
    # Fallback: common body part patterns
    if "皮肤" in text or "测一下" in text or "看看" in text:
        return "面部"  # default to face for general skin check
    return "皮肤区域"


def _has_medication_intent(text: str) -> bool:
    import re
    for kw in MEDICATION_INTENT_KEYWORDS:
        if re.search(kw, text):
            return True
    return False


def _has_skin_intent(text: str) -> bool:
    return any(kw in text for kw in SKIN_INTENT_KEYWORDS)


# ---- markdown stripping (reuse from llm_node) ----

def _strip_markdown(text: str) -> str:
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    text = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", text)
    text = re.sub(r"!\[(.+?)\]\(.+?\)", r"\1", text)
    text = re.sub(r"^[-*_]{3,}\s*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"^>\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^[\s]*[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^[\s]*\d+\.\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\|", " ", text)
    text = re.sub(r"^[\s]*[-:|\s]{3,}\s*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ---- response parser ----

def _parse_skin_response(text: str) -> Dict:
    """Extract structured fields from MedGemma response."""

    suitability = re.search(
        r"\[[•●]\s*图像适用性\]\s*(适用|不适用)", text)
    image_usable = bool(suitability and suitability.group(1) == "适用")
    if not image_usable:
        return {
            "image_usable": False,
            "status": "invalid_image",
            "description": "未确认画面中有可观察的皮肤，请对准皮肤并在充足光线下重新拍照。",
            "comparison": "", "trend": "", "advice": "",
            "risk_level": "unassessed", "risk_flags": [], "risk_detail": "",
        }

    current_match = re.search(r"\[[•●]\s*当前观察\](.*?)(?=\[[•●]|\Z)", text, re.DOTALL)
    compare_match = re.search(r"\[[•●]\s*与.*?对比\](.*?)(?=\[[•●]|\Z)", text, re.DOTALL)
    trend_match = re.search(r"\[[•●]\s*整体趋势判断\](.*?)(?=\[[•●]|\Z)", text, re.DOTALL)
    advice_match = re.search(r"\[[•●]\s*行动建议\](.*?)(?=\[⚠️|【⚠️|\Z)", text, re.DOTALL)
    risk_match = re.search(r"[⚠️【⚠️]\s*高风险提醒[】]?\s*(.*?)$", text, re.DOTALL)

    description = current_match.group(1).strip() if current_match else text[:300]

    # Inspect observed findings only; advice and negated findings are not evidence.
    risk_text = risk_match.group(1).strip() if risk_match else ""
    if re.fullmatch(r"[（(]?\s*(?:无|未见|没有|未发现)\s*(?:明显)?\s*高风险征象\s*[）)]?[。.!！]?", risk_text):
        risk_text = ""
    findings = description + "\n" + risk_text

    def observed(pattern: str) -> bool:
        for match in re.finditer(pattern, findings):
            prefix = findings[max(0, match.start() - 12):match.start()]
            if not re.search(r"(?:无|未见|未发现|没有|未观察到)\s*(?:明显的?)?\s*$", prefix):
                return True
        return False

    risk_flags = []
    if observed(r"不对称"):
        risk_flags.append("asymmetry")
    if observed(r"边界不|边缘不"):
        risk_flags.append("irregular_border")
    if observed(r"颜色不均匀|颜色不匀"):
        risk_flags.append("uneven_color")
    if observed(r"增大|扩大|变大"):
        risk_flags.append("growth")
    if observed(r"溃疡|出血|破溃"):
        risk_flags.append("ulceration")
    if observed(r"卫星灶"):
        risk_flags.append("satellite_lesion")

    risk_level = "high" if risk_text else ("medium" if risk_flags else "low")

    return {
        "image_usable": True,
        "status": "ok",
        "description": description,
        "comparison": compare_match.group(1).strip() if compare_match else "",
        "trend": trend_match.group(1).strip() if trend_match else "",
        "advice": advice_match.group(1).strip() if advice_match else "",
        "risk_level": risk_level,
        "risk_flags": risk_flags,
        "risk_detail": risk_text,
    }


def _build_tts_text(parsed: Dict) -> str:
    """Build a short TTS-friendly summary from parsed response."""
    import re

    parts = []

    desc = parsed.get("description", "")
    if desc:
        parts.append(desc[:100].rstrip("，；。"))

    if parsed.get("risk_level") == "high":
        parts.append("注意，系统标记了高风险提醒。建议尽快就医检查。")
    elif parsed.get("risk_flags"):
        parts.append("有一些需要关注的征象，请注意观察变化。")

    result = "。".join(parts)
    # Strip markdown markers that leak into TTS
    result = re.sub(r'\*+', '', result)
    result = re.sub(r'#+', '', result)
    result = re.sub(r'_+', '', result)
    result = re.sub(r'\n+', '。', result)
    return result.strip("。")


def _build_speech_detail(parsed: Dict) -> str:
    parts = []
    description = str(parsed.get("description") or "")
    if len(description) > 100:
        parts.append("画面补充观察：" + description[100:250])
    for key, label in (("comparison", "与前次对比"), ("trend", "整体趋势")):
        value = str(parsed.get(key) or "").strip()
        if value:
            parts.append(label + "：" + value[:150])
    return "。".join(parts).strip("。")


# ---- Main Node ----

class VisionBridgeNode(Node):
    def __init__(self):
        super().__init__("vision_bridge_node")

        self.declare_parameter("llm_host", "http://localhost:9099")
        self.declare_parameter("llm_model", "")
        self.declare_parameter("llm_endpoint", "/v1/chat/completions")
        self.declare_parameter("llm_timeout", 30.0)
        self.declare_parameter("skin_db_path", "")
        self.declare_parameter("history_retrieval_days", 90)
        self.declare_parameter("history_retrieval_k", 3)
        self.declare_parameter("max_tokens", 512)
        self.declare_parameter("temperature", 0.0)
        self.declare_parameter("ocr_rag_enabled", False)
        self.declare_parameter("listen_asr", False)

        self.llm_url = _local_multimodal_url(
            self.get_parameter("llm_host").value,
            self.get_parameter("llm_endpoint").value,
        )
        self.llm_model = str(self.get_parameter("llm_model").value or "")
        self._llm_session = requests.Session()
        self._llm_session.trust_env = False
        self.llm_timeout = self.get_parameter("llm_timeout").value
        self.history_days = self.get_parameter("history_retrieval_days").value
        self.history_k = self.get_parameter("history_retrieval_k").value
        self.max_tokens = self.get_parameter("max_tokens").value
        self.temperature = self.get_parameter("temperature").value
        self.listen_asr = bool(self.get_parameter("listen_asr").value)

        # Skin record store
        db_path = self.get_parameter("skin_db_path").value
        if not db_path:
            ros_home = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
            db_path = os.path.join(ros_home, "med_agent_runtime", "skin_records.db")

        from utils.skin_record_store import SkinRecordStore

        self.store = SkinRecordStore(db_path, logger=self.get_logger())
        self.get_logger().info(f"SkinRecordStore ready: {db_path}")

        # Init RAG knowledge base for medication OCR (optional — saves RAM on Orin)
        self.knowledge_base = None
        if bool(self.get_parameter("ocr_rag_enabled").value):
            try:
                from utils.rag.knowledge_base import KnowledgeBase
                ros_home = os.environ.get("ROS_HOME", os.path.join(os.path.expanduser("~"), ".ros"))
                kb_dir = os.path.join(ros_home, "med_agent_runtime", "rag_active", "documents")
                persist_dir = os.path.join(ros_home, "med_agent_runtime", "rag_active", "index")
                if not os.path.isdir(kb_dir):
                    kb_dir = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..",
                                          "src", "med_agent", "knowledge_base")
                    persist_dir = os.path.join(ros_home, "med_agent_runtime", "rag_index")
                self.knowledge_base = KnowledgeBase(kb_dir=kb_dir, persist_dir=persist_dir, top_k=2, logger=self.get_logger())
                self.knowledge_base.init()
                self.knowledge_base.build()
                self.get_logger().info("Vision KB ready for medication OCR")
            except Exception as e:
                self.get_logger().warn(f"Vision KB init failed (medication OCR won't use RAG): {e}")
        else:
            self.get_logger().info("Vision OCR RAG disabled (edge RAM save)")

        # Subscriptions
        if self.listen_asr:
            self._asr_sub = self.create_subscription(String, "/asr_result", self.on_asr, 10)
        else:
            self._asr_sub = None
            self.get_logger().info("ASR listen disabled — Agent drives capture via /capture_request")
        self._capture_req_sub = self.create_subscription(
            String, "/capture_request", self.on_capture_request, 10)
        self._capture_sub = self.create_subscription(String, "/capture_result", self.on_capture_result, 10)
        self._med_sub = self.create_subscription(String, "/medication_request", self.on_medication_request, 10)

        # Publishers
        self._capture_pub = self.create_publisher(String, "/capture_request", 10)
        self._tts_pub = self.create_publisher(String, "/tts_text_input", 10)
        self._analysis_pub = self.create_publisher(String, "/vision_analysis_result", 10)
        self._speech_detail_pub = self.create_publisher(
            String, "/speech_detail_available", 10)
        self._task_done_pub = self.create_publisher(String, "/task_done", 10)

        self._pending_capture = None  # body_part awaiting capture

        self.get_logger().info("VisionBridgeNode ready")

    # ---- ASR callback (optional; Edge Agent is preferred router) ----

    def on_asr(self, msg):
        text = msg.data

        # Check medication intent first (higher priority than skin)
        if _has_medication_intent(text):
            self.get_logger().info(f"Medication intent detected: {text[:80]}")
            self._pending_capture = {"body_part": "药品", "user_query": text,
                                      "capture_type": "medication"}
            req = json.dumps({
                "action": "capture",
                "body_part": "药品",
                "user_query": text,
                "count": 3,
            }, ensure_ascii=False)
            self._tts_pub.publish(String(
                data="好的，请把药盒正面朝上放在桌上，保持光线充足，正在拍照识别..."))
            self._capture_pub.publish(String(data=req))
            return

        if not _has_skin_intent(text):
            return  # Not vision-related, Agent handles it

        body_part = _extract_body_part(text)
        self.get_logger().info(f"Skin intent detected: part={body_part}, query={text[:80]}")

        self._pending_capture = {"body_part": body_part, "user_query": text,
                                  "capture_type": "skin"}

        req = json.dumps({
            "action": "capture",
            "body_part": body_part,
            "user_query": text,
            "count": 3,
        }, ensure_ascii=False)
        self._capture_pub.publish(String(data=req))

    def on_capture_request(self, msg):
        """Arm pending state when Agent/tool bus requests a capture."""
        try:
            req = json.loads(msg.data) if msg.data else {}
        except json.JSONDecodeError:
            return
        body_part = req.get("body_part", "皮肤区域")
        user_query = req.get("user_query", "")
        capture_type = "medication" if body_part in ("药品", "药盒", "药片") else "skin"
        self._pending_capture = {
            "body_part": body_part,
            "user_query": user_query,
            "capture_type": capture_type,
        }
        self.get_logger().info(
            f"Capture armed from Agent: type={capture_type} part={body_part}")

    # ---- capture result callback ----

    def on_medication_request(self, msg):
        """Handle medication identification request from Agent."""
        self._pending_capture = {"body_part": "药品", "user_query": msg.data,
                                  "capture_type": "medication"}
        req = json.dumps({
            "action": "capture", "body_part": "药品",
            "user_query": msg.data, "count": 1,
        }, ensure_ascii=False)
        self._capture_pub.publish(String(data=req))

    def on_capture_result(self, msg):
        result = json.loads(msg.data) if msg.data else {}
        # Reconstruct pending from result metadata when Agent-driven.
        if self._pending_capture is None and result.get("status") == "ok":
            body_part = result.get("body_part", "皮肤区域")
            capture_type = "medication" if body_part in ("药品", "药盒", "药片") else "skin"
            self._pending_capture = {
                "body_part": body_part,
                "user_query": result.get("user_query", ""),
                "capture_type": capture_type,
            }

        if self._pending_capture is None:
            return

        capture_type = self._pending_capture.get("capture_type", "skin")

        # ---- Medication path ----
        if capture_type == "medication":
            if result.get("status") != "ok":
                self._tts_pub.publish(String(data="拍照失败，请重试"))
                self._pending_capture = None
                return

            image_path = result["path"]
            user_query = self._pending_capture.get("user_query", "")
            from utils.medication_ocr import identify_medication
            from utils.medication_ocr import safe_medication_ocr_reply
            ocr_result = identify_medication(image_path, rag=self.knowledge_base)

            self.get_logger().info(f"OCR result: drug={ocr_result['drug_name']}")

            # Send OCR result + user query to LLM for a natural language answer
            import threading
            def do_med_llm():
                llm_prompt = (
                    "你是一个药物识别助手。根据OCR识别结果回答用户问题。"
                    "如果OCR识别到了具体药名，请介绍该药的功效、用法注意事项。"
                    "如果OCR未能识别，请礼貌地请用户调整药盒位置重新拍照。"
                    "用简洁友好的中文回答，不超过200字。"
                )
                ocr_text = ocr_result.get("ocr_text", "")
                drug_name = ocr_result.get("drug_name", "未能识别")
                rag_info = ocr_result.get("rag_info", "")

                context = f"用户问题：{user_query}\n\nOCR识别文字：{ocr_text}\n识别到的药品：{drug_name}"
                if rag_info and rag_info != "未找到":
                    context += f"\n\n知识库参考：{rag_info}"

                request = {
                    "messages": [
                        {"role": "user", "content": f"{llm_prompt}\n\n{context}"},
                    ],
                    "max_tokens": 300,
                    "temperature": 0.3,
                    "chat_template_kwargs": {"enable_thinking": False},
                }
                response = self._call_llm(request)
                if response:
                    import re
                    clean = response
                    # Strip MedGemma thinking trace
                    if clean.startswith("thought"):
                        clean = re.sub(r'^\d+\.\s+\*\*[^*]+\*\*[^\n]*\n?', '',
                                       clean, flags=re.MULTILINE)
                        clean = clean.replace("thought", "")
                    clean = re.sub(r'\*\*|__', '', clean)
                    clean = re.sub(r'\n{3,}', '\n\n', clean)
                    self._tts_pub.publish(String(data=safe_medication_ocr_reply(clean.strip(), ocr_result)))
                else:
                    self._tts_pub.publish(String(data=safe_medication_ocr_reply("", ocr_result)))
                self._task_done_pub.publish(String(data="done"))
                self._pending_capture = None

            threading.Thread(target=do_med_llm, daemon=True).start()
            return

        # ---- Skin path (existing) ----

        if result.get("status") != "ok":
            self._tts_pub.publish(String(data=result.get("message", "拍照失败")))
            self._pending_capture = None
            return

        body_part = self._pending_capture["body_part"]
        user_query = self._pending_capture["user_query"]
        try:
            captured_at = _capture_timestamp_iso(result.get("timestamp"))
        except (ValueError, TypeError, OverflowError, OSError) as exc:
            self.get_logger().error(f"capture timestamp rejected: {exc}")
            self._pending_capture = None
            self._tts_pub.publish(String(data="照片时间信息无效，请重新拍照。"))
            self._task_done_pub.publish(String(data="done"))
            return
        image_path = result["path"]
        self._pending_capture = None

        # 1. Retrieve history
        history = self.store.search(body_part=body_part, days=self.history_days, limit=self.history_k)
        self.get_logger().info(f"Retrieved {len(history)} history records for {body_part}")

        # 2. Build multimodal request
        request = self._build_request(image_path, body_part, user_query, history)

        # 3. Call MedGemma in background thread (~25s, don't block ROS2)
        self.get_logger().info("Calling llama-server multimodal (may take 20-30s)...")
        import threading

        def do_llm_call():
            response = self._call_llm(request)
            if response is None:
                self._tts_pub.publish(String(data="抱歉，分析服务暂时不可用，请稍后重试。"))
                self._task_done_pub.publish(String(data="done"))
                return

            self.get_logger().info(f"LLM response ({len(response)} chars)")
            parsed = _parse_skin_response(response)
            if not parsed["image_usable"]:
                self._analysis_pub.publish(String(data=json.dumps({
                    **parsed, "body_part": body_part,
                    "timestamp": captured_at, "record_id": None,
                }, ensure_ascii=False)))
                self._tts_pub.publish(String(data=parsed["description"]))
                self._task_done_pub.publish(String(data="done"))
                return

            if not history:
                parsed["comparison"] = ""
                parsed["trend"] = "暂无历史皮肤记录，不能判断变化趋势。"

            record = {
                "timestamp": captured_at,
                "body_part": body_part,
                "image_path": image_path,
                "description": parsed["description"],
                "color_desc": "", "size_desc": "", "shape_desc": "",
                "risk_flags": parsed["risk_flags"],
                "risk_level": parsed["risk_level"],
            }
            row_id = self.store.store(record)
            self.get_logger().info(f"Stored skin record id={row_id}, risk={parsed['risk_level']}")
            self._analysis_pub.publish(String(data=json.dumps({
                **parsed, "body_part": body_part,
                "timestamp": record["timestamp"], "record_id": row_id,
            }, ensure_ascii=False)))
            self._tts_pub.publish(String(data=_build_tts_text(parsed)))
            detail = _build_speech_detail(parsed)
            self._speech_detail_pub.publish(String(data=json.dumps({
                "source": "vision", "available": bool(detail), "text": detail,
            }, ensure_ascii=False)))
            self._task_done_pub.publish(String(data="done"))

        threading.Thread(target=do_llm_call, daemon=True).start()

    # ---- multimodal request ----

    def _build_request(self, image_path: str, body_part: str,
                       user_query: str, history: List[Dict]) -> Dict:
        with open(image_path, "rb") as f:
            img_b64 = base64.b64encode(f.read()).decode()

        history_text = ""
        if history:
            lines = ["<history>"]
            for i, r in enumerate(history):
                lines.append(
                    f"[记录{i + 1}] "
                    f"日期: {r['timestamp'][:10]}, "
                    f"部位: {r['body_part']}, "
                    f"描述: {r.get('description', '无')[:200]}, "
                    f"风险标记: {', '.join(r.get('risk_flags', [])) or '无'}, "
                    f"风险等级: {r.get('risk_level', 'low')}"
                )
            lines.append("</history>")
            history_text = "\n".join(lines)

        today = datetime.now().strftime("%Y-%m-%d")
        user_text = (
            f"当前日期: {today}\n"
            f"观察部位: {body_part}\n"
            f"{history_text}\n"
            f"用户问题: {user_query}\n\n"
            f"请按照 System Prompt 中指定的格式进行分析。"
        )

        user_content = [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
            {"type": "text", "text": user_text},
        ]

        return {
            "messages": [
                {"role": "system", "content": SKIN_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
        }

    def _call_llm(self, request: Dict) -> Optional[str]:
        model = getattr(self, "llm_model", "")
        payload = {**request, "model": model} if model else request
        for attempt in range(3):
            try:
                resp = self._llm_session.post(
                    self.llm_url,
                    json=payload,
                    timeout=self.llm_timeout,
                    headers={"Content-Type": "application/json"},
                    allow_redirects=False,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    choices = data.get("choices", [])
                    if choices:
                        content = choices[0].get("message", {}).get("content", "")
                        if content.strip():
                            return content
                        else:
                            self.get_logger().warn(f"LLM returned empty content")
                            return None
                self.get_logger().warn(
                    f"LLM attempt {attempt + 1}: HTTP {resp.status_code}, body={resp.text[:200]}"
                )
            except requests.exceptions.Timeout:
                self.get_logger().warn(f"LLM timeout attempt {attempt + 1}")
            except Exception as e:
                self.get_logger().error(f"LLM error attempt {attempt + 1}: {type(e).__name__}: {e}")
            time.sleep(0.5)
        return None


def main(args=None):
    rclpy.init(args=args)
    node = VisionBridgeNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
