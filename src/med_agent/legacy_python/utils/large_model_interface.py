import os
import json
import yaml
import wave
import re
from typing import Dict
import httpx
from openai import OpenAI

try:
    from ament_index_python.packages import get_package_share_directory
except Exception:
    get_package_share_directory = None


def _resolve_package_share_directory(package_name: str) -> str:
    current_dir = os.path.abspath(os.path.dirname(__file__))
    source_package_dir = os.path.abspath(os.path.join(current_dir, '..'))
    source_candidate_config = os.path.join(source_package_dir, 'config', 'med_agent_config.yaml')
    if os.path.exists(source_candidate_config):
        return source_package_dir

    if get_package_share_directory is not None:
        try:
            candidate = get_package_share_directory(package_name)
            candidate_config = os.path.join(candidate, 'config', 'med_agent_config.yaml')
            if os.path.exists(candidate_config):
                return candidate
        except Exception:
            pass

    search_roots = [
        os.path.abspath(os.path.join(current_dir, '..', '..')),
        os.path.abspath(os.path.join(current_dir, '..', '..', '..')),
    ]

    for root in search_roots:
        candidate = os.path.join(root, 'config', 'med_agent_config.yaml')
        if os.path.exists(candidate):
            return root

    return os.path.abspath(os.path.join(current_dir, '..', '..'))


class ModelInterface:
    def __init__(self, llm_platform='ollama', logger=None):
        self.llm_platform = llm_platform
        self.client = None
        self.logger = logger
        self.messages = []
        self.thinking_enabled = False
        self.llama = None          
        self.llama_model_path = ""
        self.current_model_tier = 'cloud'
        self._model_tiers = {
            'cloud': {
                'platform': 'online',
                'description': '云端大模型',
                'max_tokens': 1024,
                'temperature': 0.7
            },
            'local_small': {
                'platform': 'local_llama',
                'description': '本地小型模型',
                'max_tokens': 512,
                'temperature': 0.5,
                'n_ctx': 2048,
                'n_threads': 4
            },
            'local_tiny': {
                'platform': 'local_llama',
                'description': '本地微型模型',
                'max_tokens': 256,
                'temperature': 0.3,
                'n_ctx': 1024,
                'n_threads': 2
            }
        }
        self._model_path_map = {}
        self.init_config_param()

    def init_config_param(self):
        self.pkg_path = _resolve_package_share_directory('med_agent')
        config_param_file = os.environ.get('MED_AGENT_CONFIG')
        if not config_param_file:
            config_param_file = os.path.join(self.pkg_path, 'config', 'med_agent_config.yaml')

        if os.path.exists(config_param_file):
            with open(config_param_file, 'r', encoding='utf-8') as file:
                config_param = yaml.safe_load(file) or {}
        else:
            config_param = {}

        llm_config = dict(config_param.get('llm_node', {}).get('ros__parameters', {}) or {})
        agent_params = config_param.get('agent_node', {}).get('ros__parameters', {}) or {}
        # Host dev / agent_node params override llm_node when both present
        for key in ('llm_mode', 'offline', 'online', 'edge', 'thinking_enabled'):
            if key in agent_params:
                llm_config[key] = agent_params[key]

        self.llm_mode = llm_config.get('llm_mode', 'offline')
        self.thinking_enabled = llm_config.get('thinking_enabled', False)

        offline_config = llm_config.get('offline', {})
        self.offline_platform = offline_config.get('platform', 'llama_server')
        self.offline_host = os.environ.get(
            'MED_AGENT_OFFLINE_HOST', offline_config.get('host', 'http://localhost:8080'))
        self.offline_model = offline_config.get('model', 'default')
        self.llama_model_path = offline_config.get('model_path', '')

        online_config = llm_config.get('online', {})
        self.online_platform = online_config.get('platform', 'xiaomi_mimo')
        self.online_api_key, self.online_base_url, self.online_model = self._resolve_online_provider_config(online_config)

        self.local_asr_model_path = config_param.get('local_asr_model', '')
        self.tts_model_path = config_param.get('tts_model_path', '')

        edge_config = llm_config.get('edge', {})
        self._model_path_map = edge_config.get('model_paths', {})

    def _resolve_online_provider_config(self, online_config):
        provider_defaults = {
            'xiaomi_mimo': {
                'api_key': '',
                'base_url': 'https://api.xiaomimimo.com/v1',
                'model': 'mimo-v2-flash',
            },
            'deepseek': {
                'api_key': '',
                'base_url': 'https://api.deepseek.com',
                'model': 'deepseek-chat',
            },
        }

        provider_configs = online_config.get('providers', {})
        selected_provider = online_config.get('platform', 'xiaomi_mimo')
        selected_config = {}

        if isinstance(provider_configs, dict):
            selected_config = provider_configs.get(selected_provider, {}) or {}

        legacy_config = {k: v for k, v in online_config.items() if k in ['api_key', 'base_url', 'model']}
        merged_config = {
            **provider_defaults.get(selected_provider, {}),
            **legacy_config,
            **selected_config,
        }

        api_key = merged_config.get('api_key', '')
        if not api_key:
            for env_name in ('DEEPSEEK_API_KEY', 'OPENAI_API_KEY', 'MED_AGENT_API_KEY'):
                api_key = os.environ.get(env_name, '')
                if api_key:
                    break

        return (
            api_key,
            merged_config.get('base_url', provider_defaults.get(selected_provider, {}).get('base_url', 'https://api.deepseek.com')),
            merged_config.get('model', provider_defaults.get(selected_provider, {}).get('model', 'deepseek-chat')),
        )

    def init_llm(self):
        if self.llm_mode == 'online':
            self.client = OpenAI(
                base_url=self.online_base_url,
                api_key=self.online_api_key,
                timeout=httpx.Timeout(45.0, connect=5.0),
                max_retries=0,
            )
            if self.logger:
                self.logger.info(f'Online LLM initialized: {self.online_platform} at {self.online_base_url}')
        elif self.llm_mode == 'offline':
            if self.offline_platform == 'local_llama':
                self._init_llama_cpp()
            elif self.offline_platform == 'llama_server':
                self.client = OpenAI(
                    base_url=f'{self.offline_host}/v1',
                    api_key='not-needed',
                    timeout=60.0,
                )
                if self.logger:
                    self.logger.info(f'Offline LLM initialized: llama-server at {self.offline_host}')
            elif self.offline_platform == 'ollama':
                try:
                    from ollama import Client
                    self.client = Client(host=self.offline_host)
                    if self.logger:
                        self.logger.info(f'Offline LLM initialized: Ollama at {self.offline_host}')
                except ImportError:
                    if self.logger:
                        self.logger.error('ollama not installed; switching to llama-server fallback')
                    self.client = OpenAI(
                        base_url=f'{self.offline_host}/v1',
                        api_key='not-needed',
                        timeout=60.0,
                    )
            else:
                # Fallback: try local_llama first, then llama-server HTTP
                if not self._init_llama_cpp():
                    self.client = OpenAI(
                        base_url=f'{self.offline_host}/v1',
                        api_key='not-needed',
                        timeout=60.0,
                    )
                    if self.logger:
                        self.logger.info(f'Offline LLM: {self.offline_platform} at {self.offline_host}')
        else:
            self.client = OpenAI(
                base_url=f'{self.offline_host}/v1',
                api_key='not-needed',
                timeout=60.0,
            )
            if self.logger:
                self.logger.info(f'Default offline LLM initialized at {self.offline_host}')

    def _init_llama_cpp(self):
        """Load GGUF model in-process via llama-cpp-python (zero HTTP overhead)."""
        import os
        model_path = self.llama_model_path
        if not model_path:
            # Auto-detect: look for the model file based on model name
            search_dirs = [
                os.path.expanduser("~/Desktop/models"),
                os.path.expanduser("~/models"),
            ]
            for d in search_dirs:
                for root, _, files in os.walk(d):
                    for f in files:
                        if f.endswith('.gguf') and self.offline_model.replace('-', '')[:10] in f.replace('-', ''):
                            model_path = os.path.join(root, f)
                            break
                    if model_path:
                        break
                if model_path:
                    break
        if not model_path or not os.path.isfile(model_path):
            if self.logger:
                self.logger.warn(f'Local GGUF not found for {self.offline_model}, falling back to HTTP')
            return False
        try:
            from llama_cpp import Llama
            self.llama = Llama(
                model_path=model_path,
                n_ctx=4096,
                n_threads=4,
                n_batch=512,
                verbose=False,
            )
            self.llama_model_path = model_path
            if self.logger:
                self.logger.info(f'✅ Local LLM loaded: {os.path.basename(model_path)} '
                                 f'(ctx=4096, threads=4) — ZERO TCP copies')
            return True
        except Exception as e:
            if self.logger:
                self.logger.warn(f'Local LLM load failed: {e}')
            return False

    def switch_execution_target(self, target: str) -> bool:
        """Switch between local llama-server and cloud OpenAI-compatible API.

        Does not unload the on-device llama-server process (separate PID) — only
        retargets the HTTP client. Keeps Orin VRAM stable during route hops.
        target: 'local' | 'cloud'
        """
        target = (target or "local").lower()
        if target == "cloud":
            if not self.online_api_key and not os.environ.get("OPENAI_API_KEY"):
                # Still allow empty key if base_url is a gateway; warn only.
                if self.logger:
                    self.logger.warn("Cloud route: online api_key empty — call may fail")
            try:
                self.client = OpenAI(
                    base_url=self.online_base_url,
                    api_key=self.online_api_key or os.environ.get("OPENAI_API_KEY") or "not-needed",
                    timeout=httpx.Timeout(45.0, connect=5.0),
                    max_retries=0,
                )
                self.llm_mode = "online"
                self.current_model_tier = "cloud"
                if self.logger:
                    self.logger.info(
                        f"Execution target → cloud ({self.online_platform} {self.online_model})")
                return True
            except Exception as e:
                if self.logger:
                    self.logger.error(f"Cloud switch failed: {e}")
                return False

        # local
        try:
            if self.offline_platform == "local_llama" and self.llama is not None:
                self.llm_mode = "offline"
                self.current_model_tier = "local_small"
                if self.logger:
                    self.logger.info("Execution target → local (in-process llama)")
                return True
            self.client = OpenAI(
                base_url=f"{self.offline_host}/v1",
                api_key="not-needed",
                timeout=60.0,
            )
            self.llm_mode = "offline"
            self.current_model_tier = "local_small"
            if self.logger:
                self.logger.info(f"Execution target → local ({self.offline_host})")
            return True
        except Exception as e:
            if self.logger:
                self.logger.error(f"Local switch failed: {e}")
            return False

    def switch_model_tier(self, tier: str) -> bool:
        if tier == "cloud":
            return self.switch_execution_target("cloud")
        if tier in ("local_small", "local_tiny"):
            # Prefer retargeting llama-server; only load in-process if configured.
            if self.offline_platform == "llama_server":
                ok = self.switch_execution_target("local")
                if ok:
                    self.current_model_tier = tier
                return ok
        if tier not in self._model_tiers:
            if self.logger:
                self.logger.error(f'Unknown model tier: {tier}')
            return False
        
        if tier == self.current_model_tier:
            if self.logger:
                self.logger.info(f'Already using model tier: {tier}')
            return True
        
        tier_config = self._model_tiers[tier]
        
        if tier == 'cloud':
            return self.switch_execution_target("cloud")
        
        else:
            model_path = self._model_path_map.get(tier, '')
            if not model_path:
                search_dirs = [
                    os.path.expanduser("~/Desktop/models"),
                    os.path.expanduser("~/models"),
                    os.path.join(self.pkg_path, 'MODELS', 'llm')
                ]
                for d in search_dirs:
                    if not os.path.isdir(d):
                        continue
                    for root, _, files in os.walk(d):
                        for f in files:
                            if f.endswith('.gguf'):
                                if tier == 'local_tiny' and ('q2' in f.lower() or 'q3' in f.lower() or 'tiny' in f.lower()):
                                    model_path = os.path.join(root, f)
                                    break
                                elif tier == 'local_small' and ('q4' in f.lower() or 'small' in f.lower()):
                                    model_path = os.path.join(root, f)
                                    break
                        if model_path:
                            break
                    if model_path:
                        break
            
            if not model_path or not os.path.isfile(model_path):
                if self.logger:
                    self.logger.warn(f'No {tier} model found, falling back to existing setup')
                return False
            
            if self.llama is not None:
                if self.logger:
                    self.logger.info(f'Unloading current local LLM before switching to {tier}')
                del self.llama
                self.llama = None
            
            try:
                from llama_cpp import Llama
                n_ctx = tier_config.get('n_ctx', 2048)
                n_threads = tier_config.get('n_threads', 4)
                
                self.llama = Llama(
                    model_path=model_path,
                    n_ctx=n_ctx,
                    n_threads=n_threads,
                    n_batch=256,
                    verbose=False,
                    use_mlock=True
                )
                self.llama_model_path = model_path
                self.llm_mode = 'offline'
                self.offline_platform = 'local_llama'
                self.current_model_tier = tier
                
                if self.logger:
                    self.logger.info(f'✅ Switched to {tier} model: {os.path.basename(model_path)} '
                                     f'(ctx={n_ctx}, threads={n_threads})')
                return True
            except Exception as e:
                if self.logger:
                    self.logger.error(f'Failed to switch to {tier} model: {e}')
                return False

    def get_current_model_tier(self) -> str:
        return self.current_model_tier

    def get_model_tier_config(self, tier: str) -> Dict:
        return self._model_tiers.get(tier, {})

    def init_language(self, language):
        self.language = language
        self.system_text = {}
        if language == 'zh':
            self.system_text['text1'] = '请分析这个图像或视频'
            self.system_text['text2'] = '你好，我是医疗智能助手，请问有什么可以帮您的？'
        elif language == 'en':
            self.system_text['text1'] = 'Please analyze this image or video'
            self.system_text['text2'] = 'Hello, I am a medical AI assistant. How can I help you?'

    def init_messages(self):
        if self.language == 'zh':
            system_prompt = '你是一个专业的医疗智能助手，请用简洁友好的中文回答用户的问题。'
        else:
            system_prompt = 'You are a professional medical AI assistant. Please answer user questions concisely and friendly.'
        self.messages = [
            {'role': 'system', 'content': system_prompt},
            {'role': 'assistant', 'content': self.system_text.get('text2', 'I am ready.')}
        ]

    @staticmethod
    def _strip_thinking_trace(text: str) -> str:
        """Strip MedGemma thinking traces from the response.

        MedGemma models often prepend a thinking block like:

            thought
            Thinking Process:
            1. **Step one** description...
            2. **Step two** description...

        followed by the actual answer. Keep only the answer.
        """
        if not text:
            return text

        cleaned = text.strip()

        # Remove leading "thought" / "Thought" marker
        cleaned = re.sub(r'^(?i:thought)\s*', '', cleaned)

        # Remove "Thinking Process:" header block
        cleaned = re.sub(r'^Thinking Process:\s*', '', cleaned, flags=re.IGNORECASE)

        # Remove numbered bold steps: "1. **Title** description..."
        cleaned = re.sub(r'^\d+\.\s+\*\*[^*]+\*\*[^\n]*\n?', '', cleaned, flags=re.MULTILINE)

        # Remove any remaining standalone "thought" word
        cleaned = re.sub(r'\bthought\b', '', cleaned, flags=re.IGNORECASE)

        return cleaned.strip()

    def chat_completion(self, messages, max_tokens=512):
        try:
            if self.llama is not None:
                response = self.llama.create_chat_completion(
                    messages=messages, max_tokens=max_tokens)
                content = response['choices'][0]['message'].get('content', '')
                if content:
                    return self._strip_thinking_trace(content)
                return None

            if self.llm_mode == 'online':
                if self.client is None:
                    self.switch_execution_target('cloud')
                resp = self.client.chat.completions.create(
                    model=self.online_model,
                    messages=messages,
                    max_tokens=max_tokens,
                    stream=False,
                )
                if resp and resp.choices:
                    content = resp.choices[0].message.content
                    if content:
                        return self._strip_thinking_trace(content)
                return None
            else:
                if self.offline_platform == 'ollama':
                    response = self.client.chat(
                        model=self.offline_model,
                        messages=messages,
                        stream=False
                    )
                    if response and 'message' in response:
                        content = response['message']['content']
                        return self._strip_thinking_trace(content) if content else content
                else:
                    extra_kwargs = {
                        'model': self.offline_model,
                        'messages': messages,
                        'max_tokens': max_tokens,
                        'stream': False,
                    }
                    if not self.thinking_enabled:
                        extra_kwargs['extra_body'] = {
                            'chat_template_kwargs': {'enable_thinking': False}
                        }

                    response = self.client.chat.completions.create(**extra_kwargs)
                    if response and response.choices:
                        content = response.choices[0].message.content
                        if content:
                            return self._strip_thinking_trace(content)
                        if hasattr(response.choices[0].message, 'reasoning_content') and response.choices[0].message.reasoning_content:
                            return self._strip_thinking_trace(response.choices[0].message.reasoning_content)
                        try:
                            response_dict = response.model_dump()
                            if 'choices' in response_dict and response_dict['choices']:
                                choice = response_dict['choices'][0]
                                if 'message' in choice:
                                    message_dict = choice['message']
                                    if 'reasoning_content' in message_dict and message_dict['reasoning_content']:
                                        return self._strip_thinking_trace(message_dict['reasoning_content'])
                        except Exception:
                            pass
                        return None
            return None
        except Exception as e:
            if self.logger:
                self.logger.error(f'LLM chat completion error: {e}')
            return None

    def chat_completion_stream(self, messages, max_tokens=512):
        """Generator that yields content tokens as they arrive.

        When self.llama is set, uses in-process llama.cpp (ZERO TCP copies).
        Otherwise falls back to HTTP streaming from llama-server.
        """
        # ---- In-process llama.cpp: tokens flow directly from C++ to Python ----
        if self.llama is not None:
            try:
                for chunk in self.llama.create_chat_completion(
                    messages=messages, max_tokens=max_tokens, stream=True):
                    delta = chunk['choices'][0]['delta']
                    if 'content' in delta and delta['content']:
                        yield delta['content']
            except Exception as e:
                if self.logger:
                    self.logger.error(f'Local LLM streaming error: {e}')
                raise
            return

        # ---- HTTP streaming fallback ----
        if self.llm_mode == 'online':
            try:
                if self.client is None:
                    self.switch_execution_target('cloud')
                stream = self.client.chat.completions.create(
                    model=self.online_model,
                    messages=messages,
                    max_tokens=max_tokens,
                    stream=True,
                )
                for chunk in stream:
                    if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                        yield chunk.choices[0].delta.content
            except Exception as e:
                if self.logger:
                    self.logger.error(f'Online streaming error: {e}')
                raise
            finally:
                if 'stream' in locals() and hasattr(stream, 'close'):
                    stream.close()
            return
        else:
            try:
                model_name = self.offline_model
                extra_kwargs = {
                    'model': model_name,
                    'messages': messages,
                    'max_tokens': max_tokens,
                    'stream': True,
                }
                if not self.thinking_enabled:
                    extra_kwargs['extra_body'] = {
                        'chat_template_kwargs': {'enable_thinking': False}
                    }

                stream = self.client.chat.completions.create(**extra_kwargs)
                for chunk in stream:
                    if chunk.choices and len(chunk.choices) > 0:
                        delta = chunk.choices[0].delta
                        if delta and delta.content:
                            yield delta.content
            except Exception as e:
                if self.logger:
                    self.logger.error(f'LLM streaming error: {e}')
                raise
            return

    def init_local_asr_model(self, backend='sensevoice', vosk_model_path=None):
        if backend == 'vosk':
            return self.init_vosk_asr_model(vosk_model_path)
        # Default: SenseVoiceSmall (FunASR)
        try:
            from funasr import AutoModel
            import torch
            model_path = self.local_asr_model_path if self.local_asr_model_path else os.path.join(
                self.pkg_path, 'MODELS', 'asr', 'SenseVoiceSmall')
            device = 'cpu'  # Jetson shared-memory: keep ASR on CPU to avoid OOM
            if os.path.exists(model_path):
                self.asr_model = AutoModel(
                    model=model_path,
                    trust_remote_code=False,
                    device=device
                )
                if self.logger:
                    self.logger.info(f'Local ASR model loaded from {model_path} (device={device})')
            else:
                if self.logger:
                    self.logger.warn(f'ASR model path not found: {model_path}, ASR will use placeholder')
                self.asr_model = None
        except Exception as e:
            if self.logger:
                self.logger.error(f'Failed to load local ASR model: {e}')
            self.asr_model = None

    def init_vosk_asr_model(self, vosk_model_path=None):
        """Initialize Vosk ASR. ~66MB model, RTF < 0.1 (vs. SenseVoiceSmall 893MB, RTF 1.45)."""
        try:
            import vosk
        except ImportError:
            if self.logger:
                self.logger.error('vosk not installed; run: pip install vosk')
            return None
        if vosk_model_path is None:
            vosk_model_path = os.path.join(
                os.path.expanduser('~'), 'mydata', 'projects', 'aibot_project',
                'aibot', 'asr', 'data_vosk', 'vosk-model-small-cn-0.22'
            )
        if not os.path.isdir(vosk_model_path):
            if self.logger:
                self.logger.warn(f'Vosk model path not found: {vosk_model_path}')
            return None
        self.vosk_model = vosk.Model(vosk_model_path)
        if self.logger:
            self.logger.info(f'Vosk ASR model loaded from {vosk_model_path}')
        return self.vosk_model

    def create_vosk_recognizer(self, sample_rate=16000):
        """Create a fresh KaldiRecognizer for a new utterance."""
        import json
        from vosk import KaldiRecognizer
        rec = KaldiRecognizer(self.vosk_model, sample_rate)
        rec.SetWords(True)
        rec.SetPartialWords(True)
        return rec

    def SenseVoiceSmall_ASR(self, input_file):
        try:
            if self.asr_model is None:
                if self.logger:
                    self.logger.error('ASR model not initialized')
                return ('error', 'ASR model not initialized')

            res = self.asr_model.generate(
                input=input_file,
                batch_size_s=60,
                hotword=''
            )
            if res and len(res) > 0:
                text = self._clean_asr_text(res[0].get('text', ''))
                return ('ok', text)
            else:
                return ('error', 'No ASR result')
        except Exception as e:
            if self.logger:
                self.logger.error(f'ASR conversion error: {e}')
            return ('error', str(e))

    def _clean_asr_text(self, text: str) -> str:
        if not text:
            return ''

        cleaned = re.sub(r'<\|[^|>]+\|>', ' ', text)
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        cleaned = cleaned.replace('▁', '').strip()
        return cleaned

    def tts_model_init(self, model_type, language):
        try:
            if model_type == 'local':
                model_path = (os.environ.get('MED_AGENT_TTS_MODEL_DIR')
                              or self.tts_model_path
                              or os.path.join(self.pkg_path, 'MODELS', 'tts', language))
                if os.path.exists(model_path):
                    onnx_files = [f for f in os.listdir(model_path) if f.endswith('.onnx')]
                    if onnx_files:
                        self.tts_model = os.path.join(model_path, onnx_files[0])
                        if self.logger:
                            self.logger.info(f'TTS model loaded: {self.tts_model}')
                    else:
                        if self.logger:
                            self.logger.warn(f'No .onnx TTS model found in {model_path}')
                        self.tts_model = None
                else:
                    if self.logger:
                        self.logger.warn(f'TTS model path not found: {model_path}')
                    self.tts_model = None
            else:
                if self.logger:
                    self.logger.info('Online TTS mode selected (not implemented yet)')
                self.tts_model = None
        except Exception as e:
            if self.logger:
                self.logger.error(f'Failed to initialize TTS model: {e}')
            self.tts_model = None

    def voice_synthesis(self, text, output_path):
        try:
            if self.tts_model and os.path.exists(self.tts_model):
                self._piper_tts(text, output_path)
            else:
                self._espeak_tts(text, output_path)
        except Exception as e:
            if self.logger:
                self.logger.error(f'Voice synthesis error: {e}')
            raise e

    def _piper_tts(self, text, output_path):
        import subprocess
        import sys
        import glob

        # Try to call the piper CLI from the same virtualenv as the running Python
        piper_exe = None
        try:
            venv_bin = os.path.dirname(sys.executable)
            candidate = os.path.join(venv_bin, 'piper')
            if os.path.exists(candidate) and os.access(candidate, os.X_OK):
                piper_exe = candidate
        except Exception:
            piper_exe = None

        # Resolve config file: prefer explicit .json next to the .onnx, or any *.onnx.json in same dir
        config_file = None
        try:
            if self.tts_model:
                candidate_json = self.tts_model + '.json'
                if os.path.exists(candidate_json):
                    config_file = candidate_json
                else:
                    dirp = os.path.dirname(self.tts_model)
                    json_candidates = glob.glob(os.path.join(dirp, '*.onnx.json'))
                    if json_candidates:
                        config_file = json_candidates[0]
        except Exception:
            config_file = None

        if piper_exe and config_file and os.path.exists(self.tts_model):
            cmd = [piper_exe, '--model', self.tts_model, '--config', config_file, '--output_file', output_path]
            try:
                proc = subprocess.run(
                    cmd, input=text.encode('utf-8'), stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, check=False, timeout=8)
                if proc.returncode != 0:
                    err = proc.stderr.decode('utf-8', errors='ignore')
                    if self.logger:
                        self.logger.error(f'Piper CLI error: {err}')
                    raise RuntimeError(f'Piper CLI failed: {err}')
                if self.logger:
                    self.logger.info(f'Piper CLI saved to {output_path}')
                return
            except subprocess.TimeoutExpired as e:
                if self.logger:
                    self.logger.warn('Piper CLI timed out after 8s; falling back to eSpeak')
                self._espeak_tts(text, output_path)
                return
            except Exception as e:
                if self.logger:
                    self.logger.warn(f'Piper CLI invocation failed, falling back to binding: {e}')

        # Fallback to python-binding approach if CLI not available or failed
        try:
            import piper
            tts = piper.PiperVoice.load(self.tts_model)
            with wave.open(output_path, 'wb') as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(tts.config.sample_rate)
                tts.synthesize(text, wav_file)
            if self.logger:
                self.logger.info(f'Piper binding TTS saved to {output_path}')
        except ImportError:
            if self.logger:
                self.logger.error('piper not installed; falling back to espeak')
            self._espeak_tts(text, output_path)
        except Exception as e:
            if self.logger:
                self.logger.error(f'Piper binding TTS error: {e}')
            self._espeak_tts(text, output_path)

    def _espeak_tts(self, text, output_path):
        try:
            import subprocess
            lang = 'zh' if self.language == 'zh' else 'en'
            subprocess.run([
                'espeak-ng', '-v', lang, '-w', output_path, text
            ], check=True)
            if self.logger:
                self.logger.info(f'eSpeak-ng TTS saved to {output_path}')
        except Exception as e:
            if self.logger:
                self.logger.error(f'eSpeak-ng TTS error: {e}')
            raise e

    def piper_stream_init(self):
        """Pre-load PiperVoice for streaming synthesis. Call once, reuse across sentences."""
        try:
            import piper
            if not self.tts_model or not os.path.exists(self.tts_model):
                if self.logger:
                    self.logger.warn('No TTS model for streaming init')
                return None
            config_path = self.tts_model + '.json'
            if not os.path.exists(config_path):
                config_path = None
            self.tts_voice = piper.PiperVoice.load(self.tts_model, config_path=config_path)
            if self.logger:
                self.logger.info(
                    f'Piper streaming TTS ready '
                    f'(sample_rate={self.tts_voice.config.sample_rate} Hz)'
                )
            return self.tts_voice
        except ImportError:
            if self.logger:
                self.logger.error('piper not installed; streaming TTS unavailable')
            self.tts_voice = None
            return None
        except Exception as e:
            if self.logger:
                self.logger.error(f'Piper streaming init error: {e}')
            self.tts_voice = None
            return None

    def piper_synthesize_stream(self, text):
        """Generator that yields raw PCM int16 audio chunks for the given text."""
        if self.tts_voice is None:
            return
        for audio_bytes in self.tts_voice.synthesize_stream_raw(text):
            yield audio_bytes
