#!/usr/bin/env python3
"""Med-Agent Web UI — browser HMI with exclusive control session.

- Password / IP whitelist (optional)
- ControlSession lease: only holder may send text / capture
- Live edge status, route, telemetry timeline
"""

import json
import os
import sys
import threading
import base64
import ipaddress
import secrets
import time
import re
from uuid import uuid4

import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from std_msgs.msg import String
from rclpy.qos import QoSProfile, DurabilityPolicy

try:
    from flask import Flask, render_template, request, redirect, url_for, session, abort
    from flask_socketio import SocketIO, emit
    import cv2
except ImportError as e:
    print(f"缺少依赖: {e}")
    print("请安装: pip3 install flask flask-socketio opencv-python")
    sys.exit(1)

from ament_index_python.packages import get_package_share_directory

from utils.session_lease import ControlSession
from utils.edge_telemetry import EdgeTelemetry
from utils.device_registry import DeviceRegistry
from utils.scene_profile import SceneProfileStore
from utils.output_router import OutputRouter
from utils.human_approval import HumanApprovalGate

try:
    template_dir = os.path.join(get_package_share_directory('med_agent'), 'templates')
except Exception:
    template_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'templates')


def _resolve_config_path(*names: str) -> str:
    bases = []
    try:
        bases.append(os.path.join(get_package_share_directory('med_agent'), 'config'))
    except Exception:
        pass
    bases.append(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config'))
    for base in bases:
        for name in names:
            path = os.path.join(base, name)
            if os.path.isfile(path):
                return path
    return ""

app = Flask(__name__, template_folder=template_dir)
app.config['SECRET_KEY'] = os.environ.get('MED_AGENT_WEB_SECRET_KEY') or secrets.token_hex(32)
app.config['SESSION_TYPE'] = 'filesystem'

socketio = SocketIO(app, async_mode='threading',
                    manage_session=False)


def get_client_ip():
    return request.remote_addr


def is_ip_allowed(ip, whitelist):
    if not whitelist:
        return True
    for allowed in whitelist:
        try:
            if ipaddress.ip_address(ip) in ipaddress.ip_network(allowed, strict=False):
                return True
        except ValueError:
            pass
    return False


def _load_control_ttl() -> float:
    try:
        import yaml
        for base in (
            os.path.join(get_package_share_directory('med_agent'), 'config'),
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config'),
        ):
            path = os.path.join(base, 'orin_runtime.yaml')
            if os.path.isfile(path):
                with open(path, encoding='utf-8') as f:
                    data = yaml.safe_load(f) or {}
                return float((data.get('web_control') or {}).get('ttl_sec', 30))
    except Exception:
        pass
    return 30.0


class WebUINode(Node):
    def __init__(self):
        super().__init__("web_ui_node")

        self.declare_parameter('web_ui_port', 8080)
        self.declare_parameter('web_ui_host', '127.0.0.1')
        self.declare_parameter('web_ui_password', '')
        self.declare_parameter('web_ui_ip_whitelist', [])
        self.declare_parameter('camera_device', 0)
        self.declare_parameter('camera_width', 640)
        self.declare_parameter('camera_height', 480)
        self.declare_parameter('web_control_enabled', True)
        self.declare_parameter('web_control_ttl_sec', _load_control_ttl())
        self.declare_parameter('camera_enabled', True)

        self.port = self.get_parameter('web_ui_port').get_parameter_value().integer_value
        self.host = self.get_parameter('web_ui_host').get_parameter_value().string_value
        self.password = self.get_parameter('web_ui_password').get_parameter_value().string_value
        try:
            self.ip_whitelist = self.get_parameter(
                'web_ui_ip_whitelist').get_parameter_value().string_array_value
        except Exception:
            self.ip_whitelist = []
        self.camera_device = self.get_parameter('camera_device').get_parameter_value().integer_value
        self.camera_width = self.get_parameter('camera_width').get_parameter_value().integer_value
        self.camera_height = self.get_parameter('camera_height').get_parameter_value().integer_value
        self.control_enabled = self.get_parameter(
            'web_control_enabled').get_parameter_value().bool_value
        self.camera_enabled = self.get_parameter(
            'camera_enabled').get_parameter_value().bool_value
        ttl = self.get_parameter('web_control_ttl_sec').get_parameter_value().double_value
        self.control = ControlSession(ttl_sec=ttl or 30.0, logger=self.get_logger())
        self.telemetry = EdgeTelemetry(maxlen=64)
        self.devices = DeviceRegistry(ttl_sec=45.0, logger=self.get_logger())
        self.scenes = SceneProfileStore(
            path=_resolve_config_path('scene_profiles.yaml'),
            logger=self.get_logger(),
        )
        self.declare_parameter('private_scene', 'home')
        self.private_scene = self.get_parameter('private_scene').value
        if (self.private_scene not in self.scenes.names()
                or self.scenes.get(self.private_scene).get('anonymous')):
            raise ValueError('private_scene must name a non-anonymous scene')
        self.output = OutputRouter(
            devices=self.devices, scenes=self.scenes, logger=self.get_logger())
        self.last_ui_card = None
        self.last_ui_card_scope = None

        if self.host == '0.0.0.0':
            self.get_logger().warn(
                "Web UI 绑定到 0.0.0.0，允许所有网络访问！建议配置密码和IP白名单")

        self._text_sub = self.create_subscription(String, "/text_response", self._on_llm_text, 10)
        self._reminder_card_sub = self.create_subscription(
            String, "/reminder_card", self._on_reminder_card, 10)
        self._hitl_request_sub = self.create_subscription(
            String, "/hitl_approval_request", self._on_hitl_request,
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self._hitl_result_sub = self.create_subscription(
            String, "/hitl_approval_result", self._on_hitl_result, 10)
        self._tts_sub = self.create_subscription(String, "/tts_text_input", self._on_tts, 10)
        self._stream_sub = self.create_subscription(
            String, "/tts_sentence_input", self._on_stream_chunk, 20)
        self._tts_done_sub = self.create_subscription(
            String, "/tts_playback_done", self._on_tts_done, 10)
        self._speech_detail_sub = self.create_subscription(
            String, "/speech_detail_available", self._on_speech_detail, 10)
        self._sources_sub = self.create_subscription(String, "/rag_sources", self._on_sources, 10)
        self._cap_sub = self.create_subscription(String, "/capture_result", self._on_capture, 10)
        self._preview_sub = self.create_subscription(
            String, "/capture_preview", self._on_capture_preview, 2)
        self._ana_sub = self.create_subscription(
            String, "/vision_analysis_result", self._on_analysis, 10)
        self._asr_sub = self.create_subscription(String, "/asr_result", self._on_asr, 10)
        self._voice_state_sub = self.create_subscription(
            String, "/voice_interaction_state", self._on_voice_state,
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self._tts_volume_sub = self.create_subscription(
            String, "/tts_volume_state", self._on_tts_volume_state,
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.tts_pause_state = "resume"
        self._tts_pause_sub = self.create_subscription(
            String, "/tts_pause_state", self._on_tts_pause_state,
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self._status_sub = self.create_subscription(
            String, "/edge_agent_status", self._on_edge_status, 10)
        self._route_sub = self.create_subscription(
            String, "/edge_route_decision", self._on_edge_route, 10)

        self._asr_pub = self.create_publisher(String, "/asr_result", 10)
        self._power_wake_pub = self.create_publisher(String, "/power_wake", 10)
        self._capture_pub = self.create_publisher(String, "/capture_request", 10)
        self._tts_control_pub = self.create_publisher(String, "/tts_control", 10)
        self._mic_control_pub = self.create_publisher(
            String, "/microphone_control", 10)
        self._tts_volume_pub = self.create_publisher(String, "/tts_volume_control", 10)
        self._speech_continue_pub = self.create_publisher(
            String, "/speech_continue_request", 10)
        self._hitl_approval_pub = self.create_publisher(String, "/hitl_approval", 10)
        self._sentence_pub = self.create_publisher(
            String, "/tts_sentence_input", 20)

        self._stream_active = False
        self._speech_detail = None
        self._camera = None
        self._camera_running = False
        self._latest_frame = None

        self.conversation_history = []
        self.analysis_result = {}
        self.captured_image_path = ""
        self.edge_status = {}
        self.voice_state = {}
        self.tts_volume_percent = None
        self.last_route = {}
        self.route_history = []
        self._web_sent_texts = set()
        self._sid_to_client = {}  # socketio sid → control client_id
        self._sid_to_device = {}  # socketio sid → device_id
        self.pending_approval = None

        self.get_logger().info(
            f"Web UI ready — host={self.host} port={self.port} "
            f"control={'on' if self.control_enabled else 'off'} ttl={ttl:.0f}s "
            f"password={'on' if self.password else 'off'} "
            f"scenes={self.scenes.names()}"
        )

    def bind_output_emit(self):
        """Wire OutputRouter → Socket.IO (call after socketio is ready)."""

        def _emit(event: str, payload: dict, sids):
            if sids:
                for sid in sids:
                    socketio.emit(event, payload, to=sid)
            else:
                socketio.emit(event, payload)

        self.output.set_emit(_emit)

    def emit_private(self, event: str, payload=None):
        """Send patient-facing content only to bound displays in this scene."""
        sids = {device.get('sid') for device in
                self.devices.devices_with('display', scene=self.private_scene)
                if device.get('sid')}
        for sid in sids:
            if payload is None:
                socketio.emit(event, to=sid)
            else:
                socketio.emit(event, payload, to=sid)

    def push_assistant_text(self, text: str):
        card = self.output.make_card(
            title=(text or '')[:48] or '助手回复',
            body=text or '',
            kind='assistant',
        )
        self.last_ui_card = card
        self.last_ui_card_scope = {'scene': self.private_scene}
        summary = self.output.push(card, scene=self.private_scene)
        self.telemetry.emit(
            'ui_push', card_kind='assistant', delivered=summary.get('delivered'),
            targets=summary.get('targets'))
        return summary

    def start_camera(self):
        if not self.camera_enabled:
            self.get_logger().info("摄像头已禁用 (camera_enabled=false)")
            return
        try:
            self._camera = cv2.VideoCapture(self.camera_device)
            self._camera.set(cv2.CAP_PROP_FRAME_WIDTH, self.camera_width)
            self._camera.set(cv2.CAP_PROP_FRAME_HEIGHT, self.camera_height)
            if self._camera.isOpened():
                self._camera_running = True
                self.get_logger().info(f"摄像头已启动: /dev/video{self.camera_device}")
            else:
                self.get_logger().warn("无法打开摄像头")
        except Exception as e:
            self.get_logger().error(f"摄像头启动失败: {e}")

    def capture_frame(self):
        if self._camera and self._camera_running:
            ret, frame = self._camera.read()
            if ret:
                self._latest_frame = frame
                return frame
        return None

    def get_frame_b64(self):
        frame = self.capture_frame()
        if frame is not None:
            _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
            return base64.b64encode(buffer).decode('utf-8')
        return ""

    def require_control(self, client_id: str) -> bool:
        if not self.control_enabled:
            return True
        return self.control.has_control(client_id)

    def _on_asr(self, msg):
        text = msg.data
        if text in self._web_sent_texts:
            self._web_sent_texts.discard(text)
            return
        self.get_logger().info(f"ASR收到: {text}")
        self.conversation_history.append({
            'type': 'user', 'text': text,
            'time': self.get_clock().now().to_msg().sec,
        })
        self.telemetry.emit('session', phase='listening', source='asr')
        self.emit_private('new_message', {'type': 'user', 'text': text})

    def _on_llm_text(self, msg):
        text = msg.data
        self.get_logger().info(f"LLM回复: {text[:100]}...")
        self.conversation_history.append({
            'type': 'assistant', 'text': text,
            'time': self.get_clock().now().to_msg().sec,
        })
        self.emit_private('new_message', {'type': 'assistant', 'text': text})
        # Fan-out structured card to kiosk / other display devices
        if not text.startswith("好的，已设置提醒："):
            try:
                self.push_assistant_text(text)
            except Exception as e:
                self.get_logger().warn(f"ui_push failed: {e}")

    def _on_reminder_card(self, msg):
        try:
            data = json.loads(msg.data)
            if data.get("kind") != "reminder":
                return
            card = self.output.make_card(
                kind="reminder", title=data.get("title", "定时提醒"),
                body=data.get("body", ""),
                extra={"time": data.get("time", ""),
                       "description": data.get("description", "")},
            )
            self.last_ui_card = card
            self.last_ui_card_scope = {'scene': self.private_scene}
            self.output.push(card, scene=self.private_scene)
        except (ValueError, TypeError, AttributeError) as exc:
            self.get_logger().warn(f"invalid reminder card: {exc}")

    def _on_hitl_request(self, msg):
        try:
            data = json.loads(msg.data or "{}")
            if data.get('cleared'):
                if (self.pending_approval and data.get('request_id') ==
                        self.pending_approval.get('request_id')):
                    self.pending_approval = None
                    self.emit_private('hitl_approval_result', data)
                return
            if data.get("action") != "schedule_reminder":
                return
            if data.get('expires_at', 0) <= time.time():
                return
            self.pending_approval = data
            self.emit_private('hitl_approval_request', data)
        except (ValueError, TypeError) as exc:
            self.get_logger().warn(f"invalid HITL request: {exc}")

    def _on_hitl_result(self, msg):
        try:
            data = json.loads(msg.data or "{}")
            if (self.pending_approval and data.get('request_id') ==
                    self.pending_approval.get('request_id')):
                self.pending_approval = None
            self.emit_private('hitl_approval_result', data)
        except (ValueError, TypeError) as exc:
            self.get_logger().warn(f"invalid HITL result: {exc}")

    def _on_tts(self, msg):
        self.emit_private('tts_update', {'text': msg.data})

    def _on_stream_chunk(self, msg):
        text = msg.data
        if text.startswith('__STREAM_START__:'):
            return
        if text == '__STREAM_END__' or text.startswith('__STREAM_END__:'):
            self._stream_active = False
            self.telemetry.emit('session', phase='idle', source='stream_end')
            self.emit_private('stream_end')
            return
        if not self._stream_active:
            self._stream_active = True
            self.telemetry.emit('session', phase='speaking', source='stream')
        self.emit_private('stream_chunk', {'text': text})

    def _on_tts_done(self, msg):
        self.emit_private('speech_state', {'status': msg.data})

    def _on_voice_state(self, msg):
        try:
            self.voice_state = json.loads(msg.data)
        except json.JSONDecodeError:
            return
        self.emit_private('voice_interaction_state', self.voice_state)

    def _on_tts_pause_state(self, msg):
        state = (msg.data or "").strip()
        if state not in ("pause", "resume"):
            return
        self.tts_pause_state = state
        self.emit_private("tts_pause_state", {"state": state})

    def _on_tts_volume_state(self, msg):
        try:
            percent = int(msg.data)
        except (TypeError, ValueError):
            return
        if 0 <= percent <= 100:
            self.tts_volume_percent = percent
            self.emit_private('tts_volume_state', {'percent': percent})

    def _on_speech_detail(self, msg):
        try:
            data = json.loads(msg.data)
        except json.JSONDecodeError:
            return
        if data.get('available'):
            self._speech_detail = data
        else:
            self._speech_detail = None
        self.emit_private('speech_detail_available', {
            'available': self._speech_detail is not None,
        })

    def _on_sources(self, msg):
        try:
            data = json.loads(msg.data)
            if not data.get("route") and self.last_route:
                data["route"] = self.last_route
            self.emit_private("sources", data)
        except json.JSONDecodeError as e:
            self.get_logger().error(f"Failed to parse RAG sources: {e}")

    def _on_edge_status(self, msg):
        try:
            data = json.loads(msg.data) if msg.data else {}
        except json.JSONDecodeError:
            return
        self.edge_status = data
        phase = data.get("session_phase")
        if phase:
            self.telemetry.emit('session', phase=phase, source='agent')
        socketio.emit("edge_status", data)
        try:
            self.output.push_status(data)
        except Exception:
            pass

    def _on_edge_route(self, msg):
        try:
            data = json.loads(msg.data) if msg.data else {}
        except json.JSONDecodeError:
            return
        self.last_route = data
        entry = {**data, "time": self.get_clock().now().to_msg().sec}
        self.route_history.append(entry)
        self.route_history = self.route_history[-20:]
        self.telemetry.emit(
            'route',
            target=data.get('target'),
            complexity=data.get('complexity'),
            privacy=data.get('privacy_level'),
            reason=(data.get('reason') or '')[:80],
        )
        if data.get('handoff_reason'):
            self.telemetry.emit(
                'handoff',
                to=data.get('target'),
                reason=data.get('handoff_reason'),
            )
        socketio.emit("edge_route", entry)
        socketio.emit("telemetry", self.telemetry.recent(24))
        try:
            self.output.push_route(data)
        except Exception:
            pass

    def _on_capture(self, msg):
        try:
            data = json.loads(msg.data)
            self.captured_image_path = data.get('path', '')
            self.emit_private('capture_result', data)
        except json.JSONDecodeError:
            pass

    def _on_capture_preview(self, msg):
        try:
            data = json.loads(msg.data)
            self.emit_private('capture_preview', data)
        except json.JSONDecodeError:
            pass

    def _on_analysis(self, msg):
        try:
            data = json.loads(msg.data)
            self.analysis_result = data
            self.emit_private('analysis_result', data)
        except json.JSONDecodeError:
            pass

    def send_text_input(self, text):
        self._speech_detail = None
        self.emit_private('speech_detail_available', {'available': False})
        self._web_sent_texts.add(text)
        self.conversation_history.append({
            'type': 'user', 'text': text,
            'time': self.get_clock().now().to_msg().sec,
        })
        self.telemetry.emit('session', phase='listening', source='web')
        # Wake agent (L2 deep_idle) before dispatch — starts llama earlier than ASR path alone
        self._power_wake_pub.publish(String(data="web_send"))
        self._asr_pub.publish(String(data=text))

    def send_capture_request(self, body_part="面部", count=1):
        self._speech_detail = None
        self.emit_private('speech_detail_available', {'available': False})
        self._power_wake_pub.publish(String(data="web_capture"))
        req = json.dumps({
            "action": "capture", "body_part": body_part, "count": count,
        }, ensure_ascii=False)
        self._capture_pub.publish(String(data=req))

    def send_capture_preview(self, body_part="面部"):
        self._capture_pub.publish(String(data=json.dumps({
            "action": "preview", "body_part": body_part,
        }, ensure_ascii=False)))

    def stop_speech(self):
        self._tts_control_pub.publish(String(data="stop"))

    def set_microphone_muted(self, muted):
        self._mic_control_pub.publish(String(data="mute" if muted else "unmute"))

    def set_tts_volume(self, percent):
        self._tts_volume_pub.publish(String(data=str(percent)))

    def continue_speech(self):
        detail = self._speech_detail
        if not detail:
            return False
        self._speech_detail = None
        self.emit_private('speech_detail_available', {'available': False})
        if detail.get('source') == 'vision':
            text = str(detail.get('text') or '')[:600]
            if not text:
                return False
            turn_id = uuid4().hex
            self._sentence_pub.publish(String(data=f'__STREAM_START__:{turn_id}'))
            for part in re.split(r'(?<=[。！？；])', text):
                while part.strip():
                    self._sentence_pub.publish(String(data=part[:96].strip()))
                    part = part[96:]
            self._sentence_pub.publish(String(data=f'__STREAM_END__:{turn_id}'))
        else:
            turn_id = detail.get('turn_id')
            if not turn_id:
                return False
            self._speech_continue_pub.publish(String(data=turn_id))
        return True


web_ui_node = None


def check_ip_whitelist():
    if web_ui_node and web_ui_node.ip_whitelist:
        client_ip = get_client_ip()
        if not is_ip_allowed(client_ip, web_ui_node.ip_whitelist):
            abort(403, description=f"IP {client_ip} 不在白名单中")


def _auth_ok():
    if web_ui_node.password and session.get('authenticated') is not True:
        return False
    return True


def _socket_access_ok():
    if not web_ui_node or not _auth_ok():
        return False
    return (not web_ui_node.ip_whitelist
            or is_ip_allowed(get_client_ip(), web_ui_node.ip_whitelist))


def _private_device_authorized():
    if not _auth_ok():
        return False
    device_id = request.headers.get('X-Device-ID', '')
    token = request.headers.get('X-Device-Token', '')
    device = web_ui_node.devices.get(device_id)
    if (not device or not device.get('sid')
            or device.get('scene') != web_ui_node.private_scene
            or 'display' not in device.get('capabilities', ())):
        return False
    return web_ui_node.devices.heartbeat(device_id, token=token).get('ok') is True


def _client_id_from_request():
    data = request.get_json(silent=True) or {}
    return (
        data.get('client_id')
        or request.headers.get('X-Control-Client')
        or request.args.get('client_id')
        or ''
    )


@app.route('/')
def index():
    check_ip_whitelist()
    if not _auth_ok():
        return redirect(url_for('login'))
    return render_template('index.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    check_ip_whitelist()
    if not web_ui_node.password:
        session['authenticated'] = True
        return redirect(url_for('index'))
    if request.method == 'POST':
        password = request.form.get('password', '')
        if password == web_ui_node.password:
            session['authenticated'] = True
            return redirect(url_for('index'))
        return render_template('login.html', error='密码错误')
    return render_template('login.html', error='')


@app.route('/api/history')
def get_history():
    check_ip_whitelist()
    if not _private_device_authorized():
        return json.dumps([]), 403
    return json.dumps(web_ui_node.conversation_history)


@app.route('/api/hitl/pending')
def hitl_pending():
    check_ip_whitelist()
    if not _auth_ok():
        return {'status': 'error'}, 401
    if (not web_ui_node.require_control(_client_id_from_request()) or
            not _private_device_authorized()):
        return {'status': 'error', 'reason': 'control_required'}, 403
    pending = web_ui_node.pending_approval
    return {'request': pending if pending and pending.get('expires_at', 0) > time.time() else None}


@app.route('/api/hitl/resolve', methods=['POST'])
def hitl_resolve():
    check_ip_whitelist()
    if not _auth_ok():
        return {'ok': False, 'reason': 'auth'}, 401
    cid = _client_id_from_request()
    if not web_ui_node.require_control(cid) or not _private_device_authorized():
        return {'ok': False, 'reason': 'control_required'}, 403
    data = request.get_json(silent=True) or {}
    request_id = str(data.get('request_id', ''))
    approved = data.get('approved')
    pending = web_ui_node.pending_approval
    if not request_id or not isinstance(approved, bool):
        return {'ok': False, 'reason': 'invalid_request'}, 400
    if (not pending or request_id != pending.get('request_id') or
            pending.get('expires_at', 0) <= time.time()):
        return {'ok': False, 'reason': 'stale_request'}, 409
    web_ui_node.control.renew(cid)
    ros_home = os.environ.get('ROS_HOME', os.path.join(os.path.expanduser('~'), '.ros'))
    secret_path = os.path.join(ros_home, 'med_agent_runtime', 'hitl_channel_secret')
    try:
        with open(secret_path, 'rb') as stream:
            secret = stream.read(32)
        if len(secret) != 32:
            raise ValueError('invalid HITL secret')
    except (OSError, ValueError):
        return {'ok': False, 'reason': 'approval_channel_unavailable'}, 503
    web_ui_node._hitl_approval_pub.publish(String(data=json.dumps({
        'request_id': request_id, 'approved': approved, 'channel': 'web',
        'signature': HumanApprovalGate.sign_web_decision(secret, request_id, approved)},
        ensure_ascii=False)))
    return {'ok': True, 'request_id': request_id}


@app.route('/api/edge_state')
def get_edge_state():
    check_ip_whitelist()
    if not _auth_ok():
        return json.dumps({}), 401
    cid = _client_id_from_request()
    return json.dumps({
        "status": web_ui_node.edge_status,
        "voice_state": web_ui_node.voice_state,
        "tts_volume_percent": web_ui_node.tts_volume_percent,
        "last_route": web_ui_node.last_route,
        "route_history": web_ui_node.route_history,
        "control": web_ui_node.control.status(cid or None),
        "control_enabled": web_ui_node.control_enabled,
    }, ensure_ascii=False)


@app.route('/api/telemetry')
def get_telemetry():
    check_ip_whitelist()
    if not _auth_ok():
        return json.dumps([]), 401
    n = int(request.args.get('n', 32))
    return json.dumps(web_ui_node.telemetry.recent(n), ensure_ascii=False)


@app.route('/api/control/status')
def control_status():
    check_ip_whitelist()
    if not _auth_ok():
        return {'status': 'error'}, 401
    return web_ui_node.control.status(_client_id_from_request() or None)


@app.route('/api/control/acquire', methods=['POST'])
def control_acquire():
    check_ip_whitelist()
    if not _auth_ok():
        return {'ok': False, 'reason': 'auth'}, 401
    if not web_ui_node.control_enabled:
        return {'ok': True, 'client_id': 'disabled', 'reason': 'control_disabled'}
    data = request.get_json(silent=True) or {}
    cid = data.get('client_id')
    result = web_ui_node.control.acquire(
        cid, meta={'ip': get_client_ip(), 'ua': request.headers.get('User-Agent', '')[:80]})
    if result.get('ok'):
        web_ui_node.telemetry.emit('control', action='acquire', holder=result.get('client_id'))
        socketio.emit('control_status', web_ui_node.control.status())
    return result


@app.route('/api/control/renew', methods=['POST'])
def control_renew():
    check_ip_whitelist()
    if not _auth_ok():
        return {'ok': False}, 401
    if not web_ui_node.control_enabled:
        return {'ok': True}
    cid = _client_id_from_request()
    result = web_ui_node.control.renew(cid)
    return result


@app.route('/api/control/release', methods=['POST'])
def control_release():
    check_ip_whitelist()
    if not _auth_ok():
        return {'ok': False}, 401
    cid = _client_id_from_request()
    result = web_ui_node.control.release(cid)
    if result.get('ok'):
        web_ui_node.telemetry.emit('control', action='release', holder=cid)
        socketio.emit('control_status', web_ui_node.control.status())
    return result


@app.route('/api/send', methods=['POST'])
def send_message():
    check_ip_whitelist()
    if not _auth_ok():
        return {'status': 'error', 'message': '未登录'}, 401
    cid = _client_id_from_request()
    if not web_ui_node.require_control(cid):
        return {
            'status': 'error',
            'message': '无控制权：请先获取会话控制（或等待对方租约过期）',
            'control': web_ui_node.control.status(cid),
        }, 403
    data = request.get_json() or {}
    text = (data.get('text') or '').strip()
    if text:
        web_ui_node.control.renew(cid)
        web_ui_node.send_text_input(text)
        return {'status': 'ok'}
    return {'status': 'error', 'message': '空消息'}, 400


@app.route('/api/capture', methods=['POST'])
def capture():
    check_ip_whitelist()
    if not _auth_ok():
        return {'status': 'error', 'message': '未登录'}, 401
    cid = _client_id_from_request()
    if not web_ui_node.require_control(cid):
        return {
            'status': 'error',
            'message': '无控制权，无法拍照',
            'control': web_ui_node.control.status(cid),
        }, 403
    data = request.get_json() or {}
    body_part = data.get('body_part', '面部')
    web_ui_node.control.renew(cid)
    web_ui_node.send_capture_request(body_part=body_part)
    return {'status': 'ok'}


@app.route('/api/tts/volume', methods=['POST'])
def set_tts_volume():
    check_ip_whitelist()
    if not _auth_ok():
        return {'status': 'error', 'message': '未登录'}, 401
    cid = _client_id_from_request()
    if not web_ui_node.require_control(cid):
        return {'status': 'error', 'message': '无控制权'}, 403
    data = request.get_json(silent=True) or {}
    percent = data.get('percent')
    if type(percent) is not int or not 0 <= percent <= 100:
        return {'status': 'error', 'message': 'percent 必须为 0 至 100 的整数'}, 400
    web_ui_node.control.renew(cid)
    web_ui_node.set_tts_volume(percent)
    return {'status': 'ok', 'requested_percent': percent}


@app.route('/api/microphone/mute', methods=['POST'])
def set_microphone_mute():
    check_ip_whitelist()
    if not _auth_ok():
        return {'status': 'error', 'message': '未登录'}, 401
    cid = _client_id_from_request()
    if not web_ui_node.require_control(cid):
        return {'status': 'error', 'message': '无控制权'}, 403
    data = request.get_json(silent=True) or {}
    if type(data.get('muted')) is not bool:
        return {'status': 'error', 'message': 'muted 必须为布尔值'}, 400
    web_ui_node.control.renew(cid)
    web_ui_node.set_microphone_muted(data['muted'])
    return {'status': 'ok', 'requested_muted': data['muted']}


@app.route('/api/speech/stop', methods=['POST'])
def stop_speech():
    check_ip_whitelist()
    if not _auth_ok():
        return {'status': 'error', 'message': '未登录'}, 401
    cid = _client_id_from_request()
    if not web_ui_node.require_control(cid):
        return {'status': 'error', 'message': '无控制权'}, 403
    web_ui_node.control.renew(cid)
    web_ui_node.stop_speech()
    return {'status': 'ok'}


@app.route('/api/capture/preview', methods=['POST'])
def capture_preview():
    check_ip_whitelist()
    if not _auth_ok():
        return {'status': 'error', 'message': '未登录'}, 401
    cid = _client_id_from_request()
    if not web_ui_node.require_control(cid):
        return {'status': 'error', 'message': '无控制权'}, 403
    data = request.get_json(silent=True) or {}
    body_part = str(data.get('body_part') or '面部')[:40]
    web_ui_node.control.renew(cid)
    web_ui_node.send_capture_preview(body_part)
    return {'status': 'ok'}


@app.route('/api/speech/continue', methods=['POST'])
def continue_speech():
    check_ip_whitelist()
    if not _auth_ok():
        return {'status': 'error', 'message': '未登录'}, 401
    cid = _client_id_from_request()
    if not web_ui_node.require_control(cid):
        return {'status': 'error', 'message': '无控制权'}, 403
    if not web_ui_node.continue_speech():
        return {'status': 'error', 'message': '没有可继续朗读的内容'}, 409
    web_ui_node.control.renew(cid)
    return {'status': 'ok'}


@app.route('/api/analysis')
def get_analysis():
    check_ip_whitelist()
    if not _private_device_authorized():
        return json.dumps({}), 403
    return json.dumps(web_ui_node.analysis_result)


@app.route('/api/clear_history', methods=['POST'])
def clear_history():
    check_ip_whitelist()
    if not _auth_ok():
        return {'status': 'error', 'message': '未登录'}, 401
    cid = _client_id_from_request()
    if not web_ui_node.require_control(cid):
        return {'status': 'error', 'message': '无控制权'}, 403
    web_ui_node.conversation_history = []
    web_ui_node.emit_private('clear_history')
    return {'status': 'ok'}


@app.route('/kiosk')
def kiosk_page():
    """Fullscreen display for HDMI / waiting-room screens."""
    check_ip_whitelist()
    # Kiosk is display-only; password gate optional (same as index if set)
    if not _auth_ok():
        return redirect(url_for('login'))
    return render_template('kiosk.html')


@app.route('/api/scene')
def api_scene():
    check_ip_whitelist()
    if not _auth_ok():
        return json.dumps({}), 401
    name = request.args.get('name') or request.args.get('scene')
    return json.dumps(web_ui_node.scenes.get(name), ensure_ascii=False)


@app.route('/api/scenes')
def api_scenes():
    check_ip_whitelist()
    if not _auth_ok():
        return json.dumps([]), 401
    return json.dumps(web_ui_node.scenes.list_public(), ensure_ascii=False)


@app.route('/api/device/register', methods=['POST'])
def api_device_register():
    check_ip_whitelist()
    if not _auth_ok():
        return {'ok': False, 'reason': 'auth'}, 401
    data = request.get_json(silent=True) or {}
    scene = data.get('scene') or web_ui_node.scenes.default_scene
    profile = web_ui_node.scenes.get(scene)
    # Capability defaults from device_type; scene may strip input/capture
    caps = data.get('capabilities')
    dtype = data.get('device_type') or 'web'
    if caps is None:
        from utils.device_registry import DEFAULT_CAPS
        caps = list(DEFAULT_CAPS.get(dtype, ['display']))
        if not profile.get('allow_input') and 'chat_input' in caps:
            caps = [c for c in caps if c != 'chat_input']
        if not profile.get('allow_capture') and 'capture' in caps:
            caps = [c for c in caps if c != 'capture']
        if not profile.get('allow_control') and 'control' in caps:
            caps = [c for c in caps if c != 'control']
    try:
        rec = web_ui_node.devices.register(
            device_id=data.get('device_id'),
            device_type=dtype,
            scene=scene,
            capabilities=caps,
            meta=data.get('meta') or {},
            token=data.get('binding_token'),
        )
    except ValueError:
        return {'ok': False, 'reason': 'device_id_already_registered'}, 409
    web_ui_node.telemetry.emit(
        'device', action='register', device_id=rec.get('device_id'),
        device_type=dtype, scene=scene)
    socketio.emit('device_list', web_ui_node.devices.summary())
    return {
        'ok': True,
        **rec,
        'profile': profile,
        'private_scene': web_ui_node.private_scene,
        'last_card': web_ui_node.last_ui_card if (
            not web_ui_node.last_ui_card_scope
            or ((not web_ui_node.last_ui_card_scope.get('device_id')
                 or web_ui_node.last_ui_card_scope['device_id'] == rec['device_id'])
                and (not web_ui_node.last_ui_card_scope.get('scene')
                     or web_ui_node.last_ui_card_scope['scene'] == rec['scene']))
        ) else None,
    }


@app.route('/api/device/heartbeat', methods=['POST'])
def api_device_heartbeat():
    check_ip_whitelist()
    if not _auth_ok():
        return {'ok': False}, 401
    data = request.get_json(silent=True) or {}
    return web_ui_node.devices.heartbeat(
        data.get('device_id') or '', token=data.get('binding_token'))


@app.route('/api/device/list')
def api_device_list():
    check_ip_whitelist()
    if not _auth_ok():
        return json.dumps({}), 401
    return json.dumps(web_ui_node.devices.summary(), ensure_ascii=False)


@app.route('/api/ui/push', methods=['POST'])
def api_ui_push():
    """External/platform push: show a card on matching display devices."""
    check_ip_whitelist()
    if not _auth_ok():
        return {'ok': False, 'reason': 'auth'}, 401
    cid = _client_id_from_request()
    if not web_ui_node.require_control(cid):
        return {'ok': False, 'reason': 'no_control'}, 403
    data = request.get_json(silent=True) or {}
    card = web_ui_node.output.make_card(
        title=data.get('title') or '',
        body=data.get('body') or data.get('text') or '',
        kind=data.get('kind') or 'assistant',
        risk=data.get('risk'),
        actions=data.get('actions'),
        extra={k: v for k, v in data.items()
               if k not in ('title', 'body', 'text', 'kind', 'risk', 'actions',
                            'device_id', 'scene', 'client_id')},
    )
    web_ui_node.last_ui_card = card
    web_ui_node.last_ui_card_scope = {
        'scene': data.get('scene'), 'device_id': data.get('device_id')}
    summary = web_ui_node.output.push(
        card,
        scene=data.get('scene'),
        device_id=data.get('device_id'),
    )
    web_ui_node.telemetry.emit('ui_push', source='api', **{
        k: summary.get(k) for k in ('delivered', 'targets', 'card_kind')
    })
    return {'ok': True, 'card': card, **summary}


@socketio.on('connect')
def handle_connect():
    if not _socket_access_ok():
        return False
    if web_ui_node.edge_status:
        emit('edge_status', web_ui_node.edge_status)
    if web_ui_node.voice_state:
        emit('voice_interaction_state', web_ui_node.voice_state)
    if web_ui_node.tts_volume_percent is not None:
        emit('tts_volume_state', {'percent': web_ui_node.tts_volume_percent})
    emit('tts_pause_state', {'state': web_ui_node.tts_pause_state})
    if web_ui_node.last_route:
        emit('edge_route', web_ui_node.last_route)
    emit('control_status', web_ui_node.control.status())
    emit('telemetry', web_ui_node.telemetry.recent(24))
    emit('device_list', web_ui_node.devices.summary())


@socketio.on('device_bind')
def handle_device_bind(data):
    if not _socket_access_ok():
        emit('device_bound', {'ok': False, 'reason': 'auth'})
        return
    data = data or {}
    did = data.get('device_id')
    if not did or not web_ui_node:
        return
    if not web_ui_node.devices.bind_sid(did, request.sid,
                                        token=data.get('binding_token')):
        emit('device_bound', {'ok': False, 'reason': 'invalid_device_binding'})
        return
    previous = web_ui_node._sid_to_device.get(request.sid)
    if previous and previous != did:
        web_ui_node.devices.unregister(previous, sid=request.sid)
    web_ui_node._sid_to_device[request.sid] = did
    emit('device_bound', {'ok': True, 'device_id': did})


@socketio.on('control_acquire')
def handle_control_acquire(data):
    if not _socket_access_ok():
        emit('control_result', {'ok': False, 'reason': 'auth'})
        return
    data = data or {}
    cid = data.get('client_id')
    result = web_ui_node.control.acquire(cid, meta={'via': 'socket'})
    if result.get('ok'):
        web_ui_node._sid_to_client[request.sid] = result['client_id']
        web_ui_node.telemetry.emit('control', action='acquire', holder=result['client_id'])
        socketio.emit('control_status', web_ui_node.control.status())
    emit('control_result', result)


@socketio.on('control_renew')
def handle_control_renew(data):
    if not _socket_access_ok():
        emit('control_result', {'ok': False, 'reason': 'auth'})
        return
    data = data or {}
    cid = data.get('client_id') or web_ui_node._sid_to_client.get(request.sid)
    emit('control_result', web_ui_node.control.renew(cid or ''))


@socketio.on('control_release')
def handle_control_release(data):
    if not _socket_access_ok():
        emit('control_result', {'ok': False, 'reason': 'auth'})
        return
    data = data or {}
    cid = data.get('client_id') or web_ui_node._sid_to_client.get(request.sid)
    result = web_ui_node.control.release(cid or '')
    web_ui_node._sid_to_client.pop(request.sid, None)
    if result.get('ok'):
        socketio.emit('control_status', web_ui_node.control.status())
    emit('control_result', result)


@socketio.on('disconnect')
def handle_disconnect():
    if not web_ui_node:
        return
    cid = web_ui_node._sid_to_client.pop(request.sid, None)
    if cid:
        web_ui_node.control.release(cid)
        web_ui_node.telemetry.emit('control', action='disconnect_release', holder=cid)
        socketio.emit('control_status', web_ui_node.control.status())
    did = web_ui_node._sid_to_device.pop(request.sid, None)
    if did:
        if web_ui_node.devices.unregister(did, sid=request.sid):
            web_ui_node.telemetry.emit('device', action='disconnect', device_id=did)
            socketio.emit('device_list', web_ui_node.devices.summary())


def camera_thread():
    while True:
        if web_ui_node:
            if web_ui_node._camera_running:
                frame_b64 = web_ui_node.get_frame_b64()
                if frame_b64:
                    web_ui_node.emit_private('camera_frame', {'image': frame_b64})
            else:
                web_ui_node.emit_private('camera_frame', {'image': ''})
        socketio.sleep(0.1)


def flask_thread():
    web_ui_node.bind_output_emit()
    socketio.start_background_task(camera_thread)
    socketio.run(
        app, host=web_ui_node.host, port=web_ui_node.port,
        debug=False, allow_unsafe_werkzeug=True)


def main(args=None):
    global web_ui_node
    rclpy.init(args=args)
    web_ui_node = WebUINode()
    flask_t = threading.Thread(target=flask_thread, daemon=True)
    flask_t.start()
    camera_t = threading.Thread(target=web_ui_node.start_camera, daemon=True)
    camera_t.start()
    try:
        rclpy.spin(web_ui_node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        if web_ui_node._camera:
            web_ui_node._camera.release()
        web_ui_node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
