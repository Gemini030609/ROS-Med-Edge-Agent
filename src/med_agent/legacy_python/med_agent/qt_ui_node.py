#!/usr/bin/env python3
"""Med-Agent Qt5 UI — 实时显示语音对话和皮肤分析结果。

Subscribes to:
  /asr_result            — 用户语音识别文本
  /text_response         — LLM 回复文本
  /tts_text_input        — TTS 播报文本
  /capture_result        — 拍照结果（图片路径 + 元数据）
  /vision_analysis_result — 皮肤分析完整结果
"""

import json
import os
import sys

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTextEdit, QLabel, QGroupBox, QSplitter, QStatusBar, QPushButton,
    QScrollArea, QFrame, QSizePolicy
)
from PyQt5.QtGui import QPixmap, QFont, QColor, QPalette, QTextCursor
from PyQt5.QtCore import Qt, QTimer, pyqtSignal, QThread


_SKIN_KEYWORDS = [
    "检测.*皮肤", "看一下.*皮肤", "拍.*皮肤", "皮肤.*检测",
    "看看.*脸", "测.*皮肤", "看我.*胳膊", "看我.*手臂",
    "红疹", "皮疹", "皮肤.*怎么样", "拍个照",
]


def _is_skin_intent(text: str) -> bool:
    import re
    return any(re.search(kw, text) for kw in _SKIN_KEYWORDS)


class MedAgentUI(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Med-Agent 个人健康智能体")
        self.resize(1200, 750)

        # ---- central splitter: left=conversation, right=skin ----
        splitter = QSplitter(Qt.Horizontal)

        # ---- LEFT PANEL: conversation log ----
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(6, 6, 6, 6)

        conv_label = QLabel("对话记录")
        conv_label.setFont(QFont("Sans", 12, QFont.Bold))
        left_layout.addWidget(conv_label)

        self.conv_log = QTextEdit()
        self.conv_log.setReadOnly(True)
        self.conv_log.setFont(QFont("Sans", 11))
        left_layout.addWidget(self.conv_log)

        splitter.addWidget(left_panel)

        # ---- RIGHT PANEL: skin analysis ----
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(6, 6, 6, 6)

        # Camera / skin image
        img_group = QGroupBox("皮肤图像")
        img_layout = QVBoxLayout(img_group)
        self.image_label = QLabel("等待拍照...")
        self.image_label.setAlignment(Qt.AlignCenter)
        self.image_label.setMinimumHeight(280)
        self.image_label.setStyleSheet("background-color: #1a1a1a; border-radius: 6px;")
        self.image_label.setScaledContents(False)
        img_layout.addWidget(self.image_label)
        right_layout.addWidget(img_group)

        # Skin analysis result
        analysis_group = QGroupBox("皮肤分析结果")
        analysis_layout = QVBoxLayout(analysis_group)
        self.analysis_text = QTextEdit()
        self.analysis_text.setReadOnly(True)
        self.analysis_text.setFont(QFont("Sans", 10))
        self.analysis_text.setMaximumHeight(200)
        analysis_layout.addWidget(self.analysis_text)

        # Risk level indicator
        self.risk_label = QLabel("风险等级：—")
        self.risk_label.setFont(QFont("Sans", 12, QFont.Bold))
        analysis_layout.addWidget(self.risk_label)
        right_layout.addWidget(analysis_group)

        right_layout.addStretch()
        splitter.addWidget(right_panel)
        splitter.setSizes([700, 450])

        self.setCentralWidget(splitter)

        # ---- Status bar ----
        self.status = QStatusBar()
        self.status_label = QLabel("就绪")
        self.status.addWidget(self.status_label)
        self.status.addPermanentWidget(QLabel("节点：ASR | LLM | TTS | 摄像头 | 视觉分析"))
        self.setStatusBar(self.status)

        # ---- ROS callback timer ----
        self._pending_messages = []
        self._update_timer = QTimer()
        self._update_timer.timeout.connect(self._process_messages)
        self._update_timer.start(200)  # 5 Hz

    # ---- public slots (called from ROS thread via timer-safe queue) ----

    def add_asr(self, text: str):
        self._pending_messages.append(("asr", text))

    def add_llm_text(self, text: str):
        self._pending_messages.append(("llm_text", text))

    def add_tts(self, text: str):
        self._pending_messages.append(("tts", text))

    def add_capture(self, data: dict):
        self._pending_messages.append(("capture", data))

    def add_analysis(self, data: dict):
        self._pending_messages.append(("analysis", data))

    def add_status(self, text: str):
        self._pending_messages.append(("status", text))

    # ---- internal processing (runs on Qt main thread) ----

    def _process_messages(self):
        while self._pending_messages:
            msg_type, payload = self._pending_messages.pop(0)
            try:
                self._handle_message(msg_type, payload)
            except Exception:
                pass

    def _handle_message(self, msg_type: str, payload):
        if msg_type == "asr":
            text = str(payload)
            tag = "[皮肤检测] " if _is_skin_intent(text) else ""
            self._append_conv(f"👤 {tag}用户：{text}", "#4fc3f7")
            self.status_label.setText(f"语音输入: {text[:40]}...")

        elif msg_type == "llm_text":
            text = str(payload)[:500]
            self._append_conv(f"🤖 助手：{text}", "#81c784")
            self.status_label.setText("LLM 已回复")

        elif msg_type == "tts":
            text = str(payload)[:200]
            self._append_conv(f"🔊 播报：{text}", "#ffb74d")
            self.status_label.setText("TTS 播报中...")

        elif msg_type == "capture":
            path = payload.get("path", "")
            sharpness = payload.get("sharpness_score", 0)
            body_part = payload.get("body_part", "")
            if path and os.path.exists(path):
                pix = QPixmap(path)
                if not pix.isNull():
                    scaled = pix.scaledToWidth(420, Qt.SmoothTransformation)
                    self.image_label.setPixmap(scaled)
                    self.image_label.setText("")
            self.status_label.setText(f"拍照完成: {body_part} (清晰度 {sharpness:.0f})")

        elif msg_type == "analysis":
            desc = payload.get("description", "")[:400]
            comparison = payload.get("comparison", "")
            trend = payload.get("trend", "")
            advice = payload.get("advice", "")
            risk = payload.get("risk_level", "low")
            flags = payload.get("risk_flags", [])

            text = f"描述：{desc}"
            if comparison:
                text += f"\n\n对比：{comparison}"
            if trend:
                text += f"\n\n趋势：{trend}"
            if advice:
                text += f"\n\n建议：{advice}"
            self.analysis_text.setText(text)

            if risk == "high":
                self.risk_label.setText(f"风险等级：⚠️ 高风险！建议就医")
                self.risk_label.setStyleSheet("color: #ff5252; font-weight: bold;")
            elif risk == "medium":
                self.risk_label.setText(f"风险等级：⚡ 中度关注 ({', '.join(flags)})")
                self.risk_label.setStyleSheet("color: #ffb74d; font-weight: bold;")
            else:
                self.risk_label.setText("风险等级：✅ 低风险")
                self.risk_label.setStyleSheet("color: #81c784; font-weight: bold;")

            self.status_label.setText(f"分析完成: 风险={risk}")

        elif msg_type == "status":
            self.status_label.setText(str(payload))

    def _append_conv(self, text: str, color: str):
        self.conv_log.moveCursor(QTextCursor.End)
        self.conv_log.insertHtml(
            f'<p style="color:{color}; margin:4px 0; white-space:pre-wrap;">{text}</p>'
        )
        self.conv_log.moveCursor(QTextCursor.End)


class MedAgentUINode(Node):
    """ROS2 node that bridges topic messages to the Qt UI."""

    def __init__(self, ui: MedAgentUI):
        super().__init__("med_agent_ui")
        self.ui = ui

        self._asr_sub = self.create_subscription(String, "/asr_result", self._on_asr, 10)
        self._text_sub = self.create_subscription(String, "/text_response", self._on_llm_text, 10)
        self._tts_sub = self.create_subscription(String, "/tts_text_input", self._on_tts, 10)
        self._cap_sub = self.create_subscription(String, "/capture_result", self._on_capture, 10)
        self._ana_sub = self.create_subscription(String, "/vision_analysis_result", self._on_analysis, 10)

        self.get_logger().info("UI bridge node ready")

    def _on_asr(self, msg):
        self.ui.add_asr(msg.data)

    def _on_llm_text(self, msg):
        self.ui.add_llm_text(msg.data)

    def _on_tts(self, msg):
        self.ui.add_tts(msg.data)

    def _on_capture(self, msg):
        try:
            data = json.loads(msg.data)
        except json.JSONDecodeError:
            data = {"path": "", "status": "error"}
        self.ui.add_capture(data)

    def _on_analysis(self, msg):
        try:
            data = json.loads(msg.data)
        except json.JSONDecodeError:
            data = {}
        self.ui.add_analysis(data)


def main(args=None):
    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    # Dark palette
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(30, 30, 35))
    palette.setColor(QPalette.WindowText, QColor(220, 220, 220))
    palette.setColor(QPalette.Base, QColor(40, 40, 48))
    palette.setColor(QPalette.Text, QColor(200, 200, 200))
    palette.setColor(QPalette.Button, QColor(50, 50, 58))
    palette.setColor(QPalette.ButtonText, QColor(200, 200, 200))
    palette.setColor(QPalette.Highlight, QColor(70, 130, 180))
    app.setPalette(palette)

    ui = MedAgentUI()
    ui.show()

    rclpy.init(args=sys.argv)
    ros_node = MedAgentUINode(ui)

    # Spin ROS2 in a background thread, Qt on main thread
    import threading

    def ros_spin():
        while rclpy.ok():
            rclpy.spin_once(ros_node, timeout_sec=0.05)

    spin_thread = threading.Thread(target=ros_spin, daemon=True)
    spin_thread.start()

    exit_code = app.exec_()
    ros_node.destroy_node()
    rclpy.shutdown()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
