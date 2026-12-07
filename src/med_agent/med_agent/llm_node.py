import rclpy
import os
import json
import re
import threading
import time
import urllib.request
import urllib.error
import psutil
from rclpy.node import Node
from std_msgs.msg import String
from ament_index_python.packages import get_package_share_directory

from utils.large_model_interface import ModelInterface
from utils.rag.knowledge_base import KnowledgeBase
from utils.long_term_memory import LongTermMemoryManager
from utils.personalized_advisor import PersonalizedHealthAdvisor
from utils.vital_daemon.store import VitalStore
from utils.edge_adaptive import NetworkMonitor, SystemResourceMonitor, EdgeAdaptiveController
from utils.confidence_gate import apply_confidence_gate



def strip_markdown_for_tts(text: str) -> str:
    """Remove markdown syntax to produce clean spoken text."""
    # Remove headers (##, ###, etc.) — keep the heading text
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
    # Bold / italic
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    text = re.sub(r'\*(.+?)\*', r'\1', text)
    # Inline code
    text = re.sub(r'`(.+?)`', r'\1', text)
    # Links: [text](url) → text
    text = re.sub(r'\[(.+?)\]\(.+?\)', r'\1', text)
    # Images: ![alt](url) → alt
    text = re.sub(r'!\[(.+?)\]\(.+?\)', r'\1', text)
    # Horizontal rules
    text = re.sub(r'^[-*_]{3,}\s*$', '', text, flags=re.MULTILINE)
    # Blockquotes
    text = re.sub(r'^>\s+', '', text, flags=re.MULTILINE)
    # Unordered list markers
    text = re.sub(r'^[\s]*[-*+]\s+', '', text, flags=re.MULTILINE)
    # Ordered list markers
    text = re.sub(r'^[\s]*\d+\.\s+', '', text, flags=re.MULTILINE)
    # Table separators and pipes — replace with spaces
    text = re.sub(r'\|', ' ', text)
    text = re.sub(r'^[\s]*[-:|\s]{3,}\s*$', '', text, flags=re.MULTILINE)
    # Collapse multiple blank lines
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


class LLMNode(Node):
    def __init__(self):
        super().__init__('llm_node')
        self.init_parameters()
        self.init_llm_model()
        self.init_network_monitor()
        self.init_resource_monitor()
        self.init_rag()
        self.init_long_term_memory()
        self.init_health_advisor()
        self.init_ros_communication()
        self.get_logger().info('LLM Node initialization completed')

    def init_parameters(self):
        self.declare_parameter('language', 'zh')
        self.declare_parameter('rag_enabled', False)
        self.declare_parameter('rag_top_k', 3)
        self.declare_parameter('long_memory_enabled', False)
        self.declare_parameter('health_advisor_enabled', False)
        self.declare_parameter('memory_top_k', 3)
        self.declare_parameter('memory_root', '')
        self.declare_parameter('max_history_turns', 20)
        self.declare_parameter('auto_followup_enabled', True)
        self.declare_parameter('followup_default_days', 1)
        self.declare_parameter('reminder_list_limit', 10)
        self.declare_parameter('stream_enabled', True)

        self.language = self.get_parameter('language').get_parameter_value().string_value
        self.rag_enabled = self.get_parameter('rag_enabled').get_parameter_value().bool_value
        self.rag_top_k = self.get_parameter('rag_top_k').get_parameter_value().integer_value
        self.long_memory_enabled = self.get_parameter('long_memory_enabled').get_parameter_value().bool_value
        self.health_advisor_enabled = self.get_parameter('health_advisor_enabled').get_parameter_value().bool_value
        self.memory_top_k = self.get_parameter('memory_top_k').get_parameter_value().integer_value
        self.max_history_turns = self.get_parameter('max_history_turns').get_parameter_value().integer_value
        self.auto_followup_enabled = self.get_parameter('auto_followup_enabled').get_parameter_value().bool_value
        self.followup_default_days = self.get_parameter('followup_default_days').get_parameter_value().integer_value
        self.reminder_list_limit = self.get_parameter('reminder_list_limit').get_parameter_value().integer_value
        self.stream_enabled = self.get_parameter('stream_enabled').get_parameter_value().bool_value

        self.pkg_path = get_package_share_directory('med_agent')

        ros_home = os.environ.get('ROS_HOME', os.path.join(os.path.expanduser('~'), '.ros'))
        self.runtime_root = os.path.join(ros_home, 'med_agent_runtime')
        try:
            os.makedirs(self.runtime_root, exist_ok=True)
            test_file = os.path.join(self.runtime_root, 'test_write.tmp')
            with open(test_file, 'w') as f:
                f.write('test')
            os.remove(test_file)
        except (PermissionError, IOError):
            self.runtime_root = '/tmp/med_agent_runtime'
            os.makedirs(self.runtime_root, exist_ok=True)

        memory_root_param = self.get_parameter('memory_root').get_parameter_value().string_value
        if memory_root_param.strip():
            self.memory_root = memory_root_param
        else:
            self.memory_root = os.path.join(self.runtime_root, 'long_memory')

        self.message_file_path = os.path.join(self.runtime_root, 'conversation_message.json')
        self.rag_persist_dir = os.path.join(self.runtime_root, 'rag_data', 'kb_index')

        self.base_system_prompt = ''
        self.turn_counter = 0
        self.knowledge_base = None
        self.long_term_memory = None
        self.health_advisor = None
        self.vital_store = None
        self.init_message_file()

    def init_network_monitor(self):
        self.network_monitor = NetworkMonitor(
            logger=self.get_logger(),
            probe_url=(os.environ.get('MED_AGENT_CLOUD_PROBE_URL')
                       or self.model_client.online_base_url),
        )
        self.network_monitor.start()
        self.get_logger().info('Network monitor initialized')

    def init_resource_monitor(self):
        self.resource_monitor = SystemResourceMonitor(logger=self.get_logger())
        self.resource_monitor.start()
        self.edge = EdgeAdaptiveController(
            network=self.network_monitor,
            resources=self.resource_monitor,
            policy={'prefer_offline': True, 'default_model_tier': 'local_small', 'vram_safe': True},
            rag_top_k=self.rag_top_k,
            max_history_turns=self.max_history_turns,
            logger=self.get_logger(),
        )
        self.get_logger().info('System resource monitor + edge QoS initialized')

    def init_rag(self):
        if not self.rag_enabled:
            self.get_logger().info('RAG module is disabled')
            self.knowledge_base = None
            return

        kb_dir = os.path.join(self.pkg_path, 'knowledge_base')
        try:
            self.get_logger().info('Initializing RAG knowledge base...')
            self.knowledge_base = KnowledgeBase(
                kb_dir=kb_dir,
                persist_dir=self.rag_persist_dir,
                top_k=self.rag_top_k,
                logger=self.get_logger()
            )
            self.knowledge_base.init()
            self.knowledge_base.build()
            self.get_logger().info('RAG knowledge base ready')
        except Exception as e:
            self.get_logger().error(f'Failed to initialize RAG: {e}')
            self.knowledge_base = None

    def init_long_term_memory(self):
        if not self.long_memory_enabled:
            self.long_term_memory = None
            self.get_logger().info('Long-term memory module is disabled')
            return

        try:
            self.long_term_memory = LongTermMemoryManager(
                memory_root=self.memory_root,
                logger=self.get_logger(),
                language=self.language,
                auto_followup_enabled=self.auto_followup_enabled,
                followup_default_days=self.followup_default_days,
            )
            self.get_logger().info(f'Long-term memory ready at: {self.memory_root}')
        except Exception as e:
            self.get_logger().error(f'Failed to initialize long-term memory: {e}')
            self.long_term_memory = None

    def init_health_advisor(self):
        if not self.health_advisor_enabled:
            self.health_advisor = None
            self.vital_store = None
            self.get_logger().info('Personalized health advisor is disabled')
            return

        try:
            ros_home = os.environ.get('ROS_HOME', os.path.join(os.path.expanduser('~'), '.ros'))
            db_path = os.path.join(ros_home, 'med_agent_runtime', 'vital_records.db')
            self.vital_store = VitalStore(db_path)

            profile_path = os.path.join(self.memory_root, 'profiles', 'user_profile.json')

            self.health_advisor = PersonalizedHealthAdvisor(
                model_client=self.model_client,
                vital_store=self.vital_store,
                knowledge_base=self.knowledge_base,
                user_profile_path=profile_path,
                language=self.language,
                logger=self.get_logger(),
            )
            self.get_logger().info('Personalized health advisor ready')
        except Exception as e:
            self.get_logger().error(f'Failed to initialize health advisor: {e}')
            self.health_advisor = None
            self.vital_store = None

    def init_ros_communication(self):
        self.asr_sub = self.create_subscription(
            String,
            '/asr_result',
            self.asr_callback,
            5
        )
        self.tts_pub = self.create_publisher(String, 'tts_text_input', 5)
        self.text_pub = self.create_publisher(String, 'text_response', 5)
        self._task_done_pub = self.create_publisher(String, '/task_done', 10)
        self._sources_pub = self.create_publisher(String, '/rag_sources', 10)
        self._sentence_pub = self.create_publisher(String, '/tts_sentence_input', 20)
        self._stream_cancelled = threading.Event()
        self._stream_thread = None
        self._messages_lock = threading.Lock()

    def init_llm_model(self):
        self.model_client = ModelInterface(logger=self.get_logger())
        self.model_client.init_llm()
        self.model_client.init_language(self.language)
        self.model_client.init_messages()
        if self.model_client.messages and self.model_client.messages[0].get('role') == 'system':
            self.base_system_prompt = self.model_client.messages[0].get('content', '')
        else:
            self.base_system_prompt = '你是一个通用语音助手，负责把用户的语音内容转成自然、简洁、友好的回答。'

        self.get_logger().info(f'LLM mode: {self.model_client.llm_mode}, platform: {self.model_client.offline_platform if self.model_client.llm_mode == "offline" else self.model_client.online_platform}')

    def init_message_file(self):
        try:
            os.makedirs(os.path.dirname(self.message_file_path), exist_ok=True)
            if not os.path.exists(self.message_file_path):
                with open(self.message_file_path, 'w', encoding='utf-8') as f:
                    json.dump([], f, ensure_ascii=False, indent=2)
        except Exception as e:
            self.get_logger().error(f'Failed to initialize message file: {e}')

    def save_message_to_file(self, messages):
        try:
            with open(self.message_file_path, 'w', encoding='utf-8') as f:
                messages_to_save = messages if messages is not None else []
                history_only = [m for m in messages_to_save if m.get('role') in ['user', 'assistant']]
                max_messages = max(2, self.max_history_turns * 2)
                history_only = history_only[-max_messages:]

                final_messages = [
                    {'role': 'system', 'content': self.base_system_prompt},
                    *history_only,
                ]
                json.dump(final_messages, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self.get_logger().error(f'Failed to save messages: {e}')

    def _truncate_in_memory_history(self):
        history_only = [m for m in self.model_client.messages if m.get('role') in ['user', 'assistant']]
        max_messages = max(2, self.max_history_turns * 2)
        history_only = history_only[-max_messages:]
        self.model_client.messages = [
            {'role': 'system', 'content': self.base_system_prompt},
            *history_only,
        ]

    def _append_and_persist(self, user_text: str, response_text: str):
        self.model_client.messages.append({'role': 'user', 'content': user_text})
        self.model_client.messages.append({'role': 'assistant', 'content': response_text})
        self._truncate_in_memory_history()
        self.save_message_to_file(self.model_client.messages)

        if self.long_term_memory:
            self.long_term_memory.record_interaction(user_text=user_text, assistant_text=response_text)

    # Vision-related keywords — let vision_bridge_node handle these (don't send to LLM directly)
    VISION_KEYWORDS = [
        # Skin
        '检测.*皮肤', '看一下.*皮肤', '拍.*皮肤', '皮肤.*检测',
        '看看.*脸', '测.*皮肤', '看我.*胳膊', '看我.*手臂',
        '红疹', '皮疹', '皮肤.*怎么样', '拍个照',
        '面部', '分析.*皮肤', '检查.*皮肤', '皮肤.*情况',
        '看看.*面部', '脸上', '脸.*怎么样',
        # Medication
        '什么药', '这个药', '药是什么', '查一下药', '看看.*药',
        '识别.*药', '辨认.*药', '是不是.*药', '药丸', '药片',
        '拍一下', '拍照', '拍一张', '照一下',
    ]

    def _is_vision_intent(self, text: str) -> bool:
        import re
        for kw in self.VISION_KEYWORDS:
            if re.search(kw, text):
                return True
        return False

    def asr_callback(self, msg):
        user_text = msg.data

        if self._is_vision_intent(user_text):
            self.get_logger().info(f'Vision intent detected: {user_text} — skipping LLM')
            return
        
        if self.stream_enabled:
            self._cancel_ongoing_stream()
            self._stream_cancelled.clear()
            self._stream_thread = threading.Thread(
                target=self._stream_llm_response, args=(user_text,), daemon=True
            )
            self._stream_thread.start()
        else:
            response_text = self.get_llm_response(user_text)
            if response_text:
                self.text_pub.publish(String(data=response_text))
                tts_text = strip_markdown_for_tts(response_text)
                self.tts_pub.publish(String(data=tts_text))
                self._task_done_pub.publish(String(data="done"))

    def _cancel_ongoing_stream(self):
        """Signal any active streaming to stop."""
        self._stream_cancelled.set()
        # Publish sentinel so TTS node flushes its queue
        self._sentence_pub.publish(String(data='__STREAM_END__'))

    def _edge_adaptive_process(self, user_text: str) -> Dict:
        """Delegate to shared EdgeAdaptiveController (VRAM-safe Orin policy)."""
        decision = self.edge.decide()
        if hasattr(self.model_client, 'switch_model_tier'):
            try:
                success = self.model_client.switch_model_tier(decision['model_tier'])
                if success:
                    self.get_logger().info(f'Switched to model tier: {decision["model_tier"]}')
                else:
                    self.get_logger().warn(f'Failed to switch tier: {decision["model_tier"]}')
            except Exception as e:
                self.get_logger().error(f'Model tier switch error: {e}')
        return decision

    def _stream_llm_response(self, user_text):
        """Run in background thread: stream LLM tokens, flush on EVERY word.

        For Chinese, a "word" boundary = every 2-4 chars (typical Chinese word length).
        Each chunk is published IMMEDIATELY to /tts_sentence_input so TTS can
        start synthesizing WHILE the LLM is still generating the rest.

        This overlaps LLM generation and TTS synthesis, reducing TTFA
        (Time To First Audio) from seconds to <500ms for the first word.
        
        Supports edge-adaptive processing based on network and system resources.
        """
        try:
            decision = self._edge_adaptive_process(user_text)
            
            system_prompt = self.base_system_prompt
            
            if self.health_advisor is not None and decision['resource_level'] != 'critical':
                health_ctx = self.health_advisor.build_health_context(user_text)
                if health_ctx:
                    system_prompt = f"{self.base_system_prompt}\n\n{health_ctx}"

            rag_sources = []
            confidence_info = {'confidence': 'low', 'confidence_score': 0.0}

            if self.knowledge_base is not None and decision['rag_top_k'] > 0:
                include_graph = decision['graph_enabled']
                rag_context = self.knowledge_base.get_context_string(
                    user_text, top_k=decision['rag_top_k'], include_graph=include_graph)
                if rag_context:
                    system_prompt = f"{system_prompt}\n\n知识库信息：\n{rag_context}"
                
                confidence_info = self.knowledge_base.calculate_confidence(user_text, include_graph=include_graph)
                rag_sources = self.knowledge_base.get_sources(user_text, include_graph=include_graph)

            full_user_text = f"{system_prompt}\n\n用户问题：{user_text}" if system_prompt else user_text

            with self._messages_lock:
                history_only = [
                    dict(m) for m in self.model_client.messages
                    if m.get('role') in ('user', 'assistant')
                ]
            if history_only and history_only[0].get('role') != 'user':
                history_only.pop(0)
            if len(history_only) % 2 != 0:
                history_only = history_only[:-1]
            history_only = history_only[-decision['max_history_turns'] * 2:]

            messages_with_context = history_only + [
                {'role': 'user', 'content': full_user_text}
            ]

            if decision['streaming_mode']:
                full_response = ""
                chunk_buffer = ""
                punct_marks = set('。！？；\n，、：')
                latency = decision['latency_ms']
                flush_threshold = 6 if latency < 200 else (8 if latency < 500 else 12)

                for token in self.model_client.chat_completion_stream(messages_with_context):
                    if self._stream_cancelled.is_set():
                        self.get_logger().info('Stream cancelled')
                        return

                    full_response += token
                    chunk_buffer += token

                    has_punct = any(c in punct_marks for c in token)

                    if has_punct:
                        segments = re.split(r'([。！？；\n，、：])', chunk_buffer)
                        for i in range(0, len(segments) - 1, 2):
                            seg = segments[i].strip()
                            if seg:
                                tts_text = strip_markdown_for_tts(seg)
                                if tts_text:
                                    self._sentence_pub.publish(String(data=tts_text))
                        chunk_buffer = segments[-1] if len(segments) % 2 == 1 else ""

                    buffer_stripped = chunk_buffer.strip()
                    if len(buffer_stripped) >= flush_threshold and not has_punct:
                        tts_text = strip_markdown_for_tts(buffer_stripped)
                        if tts_text:
                            self._sentence_pub.publish(String(data=tts_text))
                        chunk_buffer = ""

                if chunk_buffer.strip() and not self._stream_cancelled.is_set():
                    tts_text = strip_markdown_for_tts(chunk_buffer.strip())
                    if tts_text:
                        self._sentence_pub.publish(String(data=tts_text))

                self._sentence_pub.publish(String(data='__STREAM_END__'))
            else:
                full_response = self.model_client.chat_completion(messages_with_context)
                if full_response and not self._stream_cancelled.is_set():
                    tts_text = strip_markdown_for_tts(full_response)
                    if tts_text:
                        self._sentence_pub.publish(String(data=tts_text))
                    self._sentence_pub.publish(String(data='__STREAM_END__'))

            if full_response and not self._stream_cancelled.is_set():
                stripped = self.model_client._strip_thinking_trace(full_response)
                if stripped:
                    self.text_pub.publish(String(data=stripped))
                    self._append_and_persist(user_text=user_text, response_text=stripped)
                    
                    if rag_sources or confidence_info:
                        sources_data = {
                            'sources': rag_sources,
                            'confidence': confidence_info.get('confidence', 'low'),
                            'confidence_score': confidence_info.get('confidence_score', 0.0),
                            'network_status': decision.get('network_status', 'online'),
                            'latency_ms': decision.get('latency_ms', 0),
                            'streaming_used': decision.get('streaming_mode', False),
                            'model_tier': decision.get('model_tier', 'cloud'),
                            'resource_level': decision.get('resource_level', 'normal'),
                            'cpu_percent': decision.get('cpu_percent', 0),
                            'memory_percent': decision.get('memory_percent', 0),
                            'temperature': decision.get('temperature', 0),
                            'rag_top_k': decision.get('rag_top_k', self.rag_top_k),
                            'graph_enabled': decision.get('graph_enabled', True)
                        }
                        self._sources_pub.publish(String(data=json.dumps(sources_data, ensure_ascii=False)))

            self._task_done_pub.publish(String(data="done"))

        except Exception as e:
            self.get_logger().error(f'Streaming LLM error: {e}')
            self._task_done_pub.publish(String(data="done"))

    def get_llm_response(self, user_text):
        try:
            decision = self._edge_adaptive_process(user_text)

            system_prompt = self.base_system_prompt
            if self.health_advisor is not None and decision['resource_level'] != 'critical':
                health_ctx = self.health_advisor.build_health_context(user_text)
                if health_ctx:
                    system_prompt = f"{self.base_system_prompt}\n\n{health_ctx}"

            rag_sources = []
            confidence_info = {'confidence': 'low', 'confidence_score': 0.0}

            if self.knowledge_base is not None and decision['rag_top_k'] > 0:
                include_graph = decision['graph_enabled']
                rag_context = self.knowledge_base.get_context_string(
                    user_text, top_k=decision['rag_top_k'], include_graph=include_graph)
                if rag_context:
                    system_prompt = f"{system_prompt}\n\n知识库信息：\n{rag_context}"
                
                confidence_info = self.knowledge_base.calculate_confidence(user_text, include_graph=include_graph)
                rag_sources = self.knowledge_base.get_sources(user_text, include_graph=include_graph)

            full_user_text = f"{system_prompt}\n\n用户问题：{user_text}" if system_prompt else user_text

            history_only = [
                dict(m) for m in self.model_client.messages
                if m.get('role') in ('user', 'assistant')
            ]
            if history_only and history_only[0].get('role') != 'user':
                history_only.pop(0)
            if len(history_only) % 2 != 0:
                history_only = history_only[:-1]
            history_only = history_only[-decision['max_history_turns'] * 2:]

            messages_with_context = history_only + [
                {'role': 'user', 'content': full_user_text}
            ]

            response = self.model_client.chat_completion(messages_with_context)
            if response:
                self._append_and_persist(user_text=user_text, response_text=response)
                self.turn_counter += 1
                
                if rag_sources or confidence_info:
                    sources_data = {
                        'sources': rag_sources,
                        'confidence': confidence_info.get('confidence', 'low'),
                        'confidence_score': confidence_info.get('confidence_score', 0.0),
                        'network_status': decision.get('network_status', 'online'),
                        'latency_ms': decision.get('latency_ms', 0),
                        'streaming_used': False,
                        'model_tier': decision.get('model_tier', 'cloud'),
                        'resource_level': decision.get('resource_level', 'normal'),
                        'cpu_percent': decision.get('cpu_percent', 0),
                        'memory_percent': decision.get('memory_percent', 0),
                        'temperature': decision.get('temperature', 0),
                        'rag_top_k': decision.get('rag_top_k', self.rag_top_k),
                        'graph_enabled': decision.get('graph_enabled', True)
                    }
                    self._sources_pub.publish(String(data=json.dumps(sources_data, ensure_ascii=False)))
                
                return response

            self.get_logger().error('LLM returned empty response')
            return None
        except Exception as e:
            self.get_logger().error(f'LLM chat completion error: {e}')
            return None


def main(args=None):
    rclpy.init(args=args)
    llm_node = LLMNode()
    try:
        rclpy.spin(llm_node)
    except KeyboardInterrupt:
        pass
    finally:
        llm_node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
