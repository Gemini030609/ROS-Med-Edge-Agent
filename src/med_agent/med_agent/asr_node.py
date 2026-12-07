import os
import json
import hashlib
import re
import time

import med_agent_cpp
import rclpy
from ament_index_python.packages import get_package_share_directory
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from std_msgs.msg import String
from utils.large_model_interface import ModelInterface


WAKE_PATTERNS = [
    r"你\s*好\s*你\s*好",
    r"您\s*好\s*您\s*好",
    r"嘿.*助手",
    r"小.*助手",
    r"hi.*assistant",
    r"hello.*assistant",
]

_VOSK_FRAME_SIZE = 4096
_SENSEVOICE_READY = False  # set True after first successful load


class ASRNode(Node):
    def __init__(self):
        super().__init__("asr_node")
        self.init_parameters()
        self.init_capture()
        self.init_models()
        self.init_ros_communication()
        self.get_logger().info("ASR Node initialized — hybrid Vosk+SenseVoiceSmall")

    def init_parameters(self):
        self.declare_parameter("VAD_MODE", 1)
        self.declare_parameter("sample_rate", 16000)
        self.declare_parameter("frame_duration_ms", 30)
        self.declare_parameter("silence_duration_sec", 1.0)
        self.declare_parameter("language", "zh")
        self.declare_parameter("use_online_asr", False)
        self.declare_parameter("mic_index", -1)
        self.declare_parameter("wake_ack_enabled", True)
        self.declare_parameter("asr_backend", "hybrid")
        self.declare_parameter("vosk_model_path", "")
        self.declare_parameter("playback_gate_timeout_sec", 60.0)
        self.declare_parameter("task_gate_timeout_sec", 120.0)

        self.VAD_MODE = self.get_parameter("VAD_MODE").get_parameter_value().integer_value
        self.sample_rate = self.get_parameter("sample_rate").get_parameter_value().integer_value
        self.frame_duration_ms = self.get_parameter("frame_duration_ms").get_parameter_value().integer_value
        self.silence_duration_sec = self.get_parameter("silence_duration_sec").get_parameter_value().double_value
        self.language = self.get_parameter("language").get_parameter_value().string_value
        self.use_online_asr = self.get_parameter("use_online_asr").get_parameter_value().bool_value
        self.mic_index = self.get_parameter("mic_index").get_parameter_value().integer_value
        self.wake_ack_enabled = self.get_parameter("wake_ack_enabled").get_parameter_value().bool_value
        self.asr_backend = self.get_parameter("asr_backend").get_parameter_value().string_value
        self.vosk_model_path = self.get_parameter("vosk_model_path").get_parameter_value().string_value or ""
        self.playback_gate_timeout_sec = max(
            0.0,
            self.get_parameter("playback_gate_timeout_sec").get_parameter_value().double_value,
        )
        self.task_gate_timeout_sec = max(
            0.0,
            self.get_parameter("task_gate_timeout_sec").get_parameter_value().double_value,
        )

        self.frame_bytes = int(self.sample_rate * self.frame_duration_ms / 1000)
        self.max_silence_frames = max(1, int(round(self.silence_duration_sec * 1000 / self.frame_duration_ms)))
        self.pkg_path = get_package_share_directory("med_agent")
        self.user_speech_dir = os.path.join(self.pkg_path, "resources_file", "user_speech.wav")

    def init_capture(self):
        """C++ audio capturer for Vosk-sized frames."""
        fmt = med_agent_cpp.AudioFormat()
        fmt.sample_rate = self.sample_rate
        fmt.frame_duration_ms = int(_VOSK_FRAME_SIZE / self.sample_rate * 1000)
        self.capturer = med_agent_cpp.AudioCapturer(fmt)
        self.capturer.set_vad_mode(self.VAD_MODE)
        self.capturer.set_status_callback(self._on_capture_status)
        self._vosk_engine = None  # created in init_models

    def init_models(self):
        """Vosk in C++ (zero audio copy). SenseVoiceSmall for high-accuracy rerank."""
        self.model_interface = ModelInterface()

        # C++ VoskEngine: PortAudio → Vosk all in C++, only text crosses to Python
        self._vosk_engine = med_agent_cpp.VoskEngine()
        vosk_path = self.vosk_model_path
        if not vosk_path:
            vosk_path = "/home/jetson/mydata/projects/aibot_project/aibot/asr/data_vosk/vosk-model-small-cn-0.22"
        ok = self._vosk_engine.load_model(vosk_path)
        if ok:
            self.get_logger().info("✅ C++ Vosk 已加载 (流式检测, 零音频拷贝)")
        else:
            self.get_logger().error("❌ C++ Vosk 加载失败")
            self._vosk_ok = False
            return
        self._vosk_ok = True

        # SenseVoiceSmall for high-accuracy rerank (loaded lazily)
        self._sensevoice_loaded = False
        try:
            self.model_interface.init_local_asr_model(backend='sensevoice')
            self._sensevoice_loaded = True
            self.get_logger().info("✅ SenseVoiceSmall 已加载 (高精度识别)")
        except Exception as e:
            self.get_logger().warn(f"SenseVoiceSmall 未加载: {e}，将仅用 Vosk")

    def _on_capture_status(self, msg: str):
        self.get_logger().info(msg)

    def _resolve_input_device_index(self):
        if self.mic_index >= 0:
            devices = med_agent_cpp.AudioCapturer.enumerate_devices()
            for d in devices:
                if d.index == self.mic_index and d.max_input_channels > 0:
                    return d.index, d
            self.get_logger().warn(f"mic_index={self.mic_index} not valid, auto-detecting")

        preferred = ['pulse', 'sysdefault', 'default']
        devices = med_agent_cpp.AudioCapturer.enumerate_devices()

        for d in devices:
            if d.max_input_channels <= 0:
                continue
            if any(p in d.name.lower() for p in preferred):
                return d.index, d

        for d in devices:
            if d.max_input_channels > 0:
                name_l = d.name.lower()
                if 'usb' in name_l or 'audio' in name_l:
                    return d.index, d

        default = med_agent_cpp.AudioCapturer.default_input_device()
        if default.index >= 0 and default.max_input_channels > 0:
            return default.index, default

        for d in devices:
            if d.max_input_channels > 0:
                return d.index, d
        return None, None

    def init_ros_communication(self):
        self.asr_pub = self.create_publisher(String, "asr_result", 5)
        self._tts_pub = self.create_publisher(String, "/tts_text_input", 10)
        self._busy = False
        # ASR must not reopen the microphone while the answer is still playing.
        # This is intentionally a small state machine: callbacks never sleep.
        self._task_done_seen = False
        self._task_done_at = None
        self._pending_turn_id = None
        self._sent_at = None
        self._input_hash = None
        self._completed_tts_turns = set()
        self._task_done_sub = self.create_subscription(
            String, "/voice_task_done", self._on_task_done, 10)
        self._playback_done_sub = self.create_subscription(
            String, "/tts_turn_playback_done", self._on_playback_done, 10)

    @staticmethod
    def _strip_wake_prefix(text: str):
        if not text:
            return None, None
        clean = text.strip()
        for pat in WAKE_PATTERNS:
            m = re.match(pat, clean)
            if m:
                remainder = clean[m.end():].strip()
                return m.group(), remainder if remainder else ""
        return None, None

    def _on_task_done(self, msg):
        if not self._busy:
            return
        try:
            payload = json.loads(msg.data)
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        if (not payload.get("turn_id")
                or payload.get("input_hash") != self._input_hash
                or not isinstance(payload.get("started_at"), (int, float))
                or self._sent_at is None
                or payload["started_at"] < self._sent_at):
            return
        self._task_done_seen = True
        self._task_done_at = time.monotonic()
        self._pending_turn_id = payload.get("turn_id")
        if not payload.get("tts_expected", True):
            self._unlock_after_playback("no_tts_expected")
            return
        if self._pending_turn_id and self._pending_turn_id in self._completed_tts_turns:
            self._completed_tts_turns.discard(self._pending_turn_id)
            self._unlock_after_playback("playback_done")
            return
        self.get_logger().info(
            "Task done; waiting for this turn's TTS playback before listening")

    def _on_playback_done(self, msg):
        try:
            payload = json.loads(msg.data)
        except (TypeError, ValueError, json.JSONDecodeError):
            payload = {}
        turn_id = payload.get("turn_id")
        if not turn_id:
            return
        if self._busy and self._task_done_seen and turn_id == self._pending_turn_id:
            self._unlock_after_playback("playback_done")
        else:
            self._completed_tts_turns.add(turn_id)
            if len(self._completed_tts_turns) > 128:
                self._completed_tts_turns.pop()

    def _unlock_after_playback(self, reason):
        if not self._busy:
            return
        self._busy = False
        self._task_done_seen = False
        self._task_done_at = None
        self._pending_turn_id = None
        self._input_hash = None
        self._sent_at = None
        self.get_logger().info(f"=== BACK TO SLEEP ({reason}) ===")

    def _poll_playback_gate(self):
        """Release ASR after playback, with a bounded missing-event fallback."""
        if not self._busy:
            return
        if not self._task_done_seen:
            if (self._sent_at is not None
                    and time.monotonic() - self._sent_at >= self.task_gate_timeout_sec):
                self._unlock_after_playback("task_timeout")
            return
        if self._task_done_at is None:
            return
        if time.monotonic() - self._task_done_at >= self.playback_gate_timeout_sec:
            self._unlock_after_playback("playback_timeout")

    def _send_cmd(self, cmd_text: str):
        self.get_logger().info(f"🚀 Command → Agent: {cmd_text}")
        self._busy = True
        self._task_done_seen = False
        self._task_done_at = None
        self._pending_turn_id = None
        self._sent_at = time.monotonic()
        self._input_hash = hashlib.sha256(cmd_text.encode("utf-8")).hexdigest()
        self.asr_pub.publish(String(data=cmd_text))

    def _run_sensevoice_async(self, wav_path, vosk_text):
        """Run SenseVoiceSmall in the current thread (blocking ~1-2s).
        Called after Vosk has already provided the wake-word trigger.
        """
        if not self._sensevoice_loaded:
            return vosk_text
        try:
            result = self.model_interface.SenseVoiceSmall_ASR(wav_path)
            if result[0] == 'ok' and len(result[1]) > 2:
                return result[1]
        except Exception as e:
            self.get_logger().warn(f"SenseVoice failed: {e}")
        return vosk_text

    # ---- main hybrid loop ----

    def main_loop(self):
        if not self._vosk_ok:
            self.get_logger().error("Vosk not available, cannot start")
            return

        resolved_index, resolved_info = self._resolve_input_device_index()
        if resolved_info is not None:
            self.get_logger().info(f"Using input device {resolved_index}: {resolved_info.name}")
        if not self.capturer.open(device_index=resolved_index if resolved_index is not None else -1):
            self.get_logger().error("Failed to open audio capture")
            return

        self.get_logger().info('=' * 50)
        self.get_logger().info('🎤 混合 ASR 模式：Vosk 流式检测 + SenseVoiceSmall 精准识别')
        self.get_logger().info('   说 "你好你好/您好您好 + 指令" 一口气说完')
        self.get_logger().info('=' * 50)

        try:
            self._hybrid_loop()
        finally:
            self.capturer.close()

    def _hybrid_loop(self):
        """C++ VoskEngine does capture+VAD+ASR in native code.
        Only recognized text crosses to Python. Zero audio copy."""
        while rclpy.ok():
            if self._busy:
                self._poll_playback_gate()
                rclpy.spin_once(self, timeout_sec=0.5)
                continue

            self.get_logger().info("🎤 聆听中...")

            # ---- C++ does everything: PortAudio → Vosk → text ----
            vosk_text = self._vosk_engine.listen_once(
                self.capturer,
                on_partial=lambda p: self.get_logger().info(f"  ↪ {p}"),
                on_status=lambda s: self.get_logger().info(f"  [{s}]"),
                sample_rate_hz=float(self.sample_rate))

            if self._busy:
                continue

            if not vosk_text or len(vosk_text) < 2:
                continue

            self.get_logger().info(f'📝 Vosk: \"{vosk_text}\"')
            final_text = vosk_text

            # ---- Phase 2: wake word + command dispatch ----
            wake_word, remainder = self._strip_wake_prefix(final_text)

            if wake_word and remainder:
                self.get_logger().info(f"=== WAKE+CMD: {remainder} ===")
                self._send_cmd(remainder)
                continue

            if wake_word and not remainder:
                self.get_logger().info("=== WAKE ===")
                if self.wake_ack_enabled:
                    self._tts_pub.publish(String(data="我在"))
                # Listen for command
                self.get_logger().info("🎤 聆听指令...")
                cmd_text = self._vosk_engine.listen_once(
                    self.capturer,
                    on_partial=lambda p: self.get_logger().info(f"  ↪ {p}"),
                    on_status=lambda s: self.get_logger().info(f"  [{s}]"),
                    sample_rate_hz=float(self.sample_rate))

                if not cmd_text or len(cmd_text) < 2:
                    continue

                self.get_logger().info(f"📝 指令: \"{cmd_text}\"")
                wk2, rm2 = self._strip_wake_prefix(cmd_text)
                if wk2 and rm2:
                    self._send_cmd(rm2)
                elif wk2:
                    if self.wake_ack_enabled:
                        self._tts_pub.publish(String(data="在呢，请说"))
                else:
                    self._send_cmd(cmd_text)
                continue

            # Pattern C: no wake word
            self.get_logger().debug(f"No wake word: {final_text[:40]}")


def main(args=None):
    rclpy.init(args=args)
    node = ASRNode()
    try:
        node.main_loop()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
