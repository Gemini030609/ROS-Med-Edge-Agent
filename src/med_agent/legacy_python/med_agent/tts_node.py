import os
import queue
import threading
import time
import tempfile
import io
import json
import wave
import shutil
import subprocess
import signal

import numpy as np
import rclpy
from ament_index_python.packages import get_package_share_directory
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from rclpy.qos import QoSProfile, DurabilityPolicy
from std_msgs.msg import String
from utils.large_model_interface import ModelInterface

import med_agent_cpp
from utils.zero_copy_integration import ZeroCopyRelay


_STREAM_END_SENTINEL = '__STREAM_END__'
_STREAM_END_PREFIX = '__STREAM_END__:'
_STREAM_START_PREFIX = '__STREAM_START__:'
_STREAM_STOP_PREFIX = '__STREAM_STOP__:'


class TTSNode(Node):
    def __init__(self):
        super().__init__('tts_node')
        self.get_logger().info('TTS Node is starting...')
        self.init_parameters()
        self.model_client = ModelInterface()
        self.model_client.init_language(self.language)
        self.init_tts()
        self.init_audio_playback()
        self.init_ros_communication()
        self._init_streaming_pipelined()
        self.get_logger().info('TTS Node initialization completed')

    def init_parameters(self):
        self.declare_parameter('language', 'zh')
        self.declare_parameter('use_online_tts', False)
        self.declare_parameter('stream_enabled', True)
        # Prefer PulseAudio when it is present.  Jetson's default PortAudio
        # ALSA alias can open successfully but reject long PCM writes.
        self.declare_parameter('output_device', 'pulse')
        self.declare_parameter('volume_percent', 100)

        self.language = self.get_parameter('language').get_parameter_value().string_value
        self.use_online_tts = self.get_parameter('use_online_tts').get_parameter_value().bool_value
        self.stream_enabled = self.get_parameter('stream_enabled').get_parameter_value().bool_value
        self.output_device = self.get_parameter('output_device').get_parameter_value().string_value
        self.volume_percent = max(0, min(100, int(self.get_parameter('volume_percent').value)))

        self.pkg_path = get_package_share_directory('med_agent')
        runtime_audio_dir = os.path.join(
            os.environ.get('ROS_HOME', os.path.expanduser('~/.ros')),
            'med_agent_runtime', 'audio')
        os.makedirs(runtime_audio_dir, exist_ok=True)
        if self.use_online_tts:
            self.tts_output_path = os.path.join(runtime_audio_dir, 'tts_output.mp3')
        else:
            self.tts_output_path = os.path.join(runtime_audio_dir, 'tts_output.wav')

        self.get_logger().info(f'Language: {self.language}')
        self.get_logger().info(f'Using online TTS: {self.use_online_tts}')
        self.get_logger().info(f'Streaming TTS: {self.stream_enabled}')

    def init_tts(self):
        model_type = 'online' if self.use_online_tts else 'local'
        self.model_client.tts_model_init(model_type, self.language)
        self.get_logger().info(f'TTS initialized with {model_type} model')

    def init_audio_playback(self):
        """Initialize C++ playback, preferring ALSA mmap (zero-copy) over PortAudio."""
        if os.environ.get('MED_AGENT_TTS_NO_PLAYBACK', '').lower() in ('1', 'true', 'yes'):
            self._playback = None
            self._alsa_mmap = None
            self._paplay = None
            self.get_logger().warn('Audio playback disabled by MED_AGENT_TTS_NO_PLAYBACK')
            return
        # Try AlsaMmapPlayer first (zero-copy DMA, eliminates Pa_WriteStream copy)
        self._playback = None
        self._alsa_mmap = None
        self._paplay = shutil.which('paplay') if self.output_device.lower() in (
            'pulse', 'pulseaudio') else None
        use_alsa_mmap = getattr(self, 'output_device', '') != 'PortAudio'
        if use_alsa_mmap:
            try:
                from med_agent_cpp import AlsaMmapPlayer
                self._alsa_mmap = AlsaMmapPlayer()
                for dev in ['hw:0,0']:
                    if self._alsa_mmap.open(dev, sample_rate=22050, channels=1):
                        self.get_logger().info(
                            f'Audio playback: ALSA mmap DMA (device={dev}, sr=22050) — ZERO intermediate copy')
                        return
                self._alsa_mmap.close()
                self._alsa_mmap = None
            except Exception:
                self._alsa_mmap = None

        # Fallback to PortAudio
        self._playback = med_agent_cpp.AudioPlayback()
        opened = False
        if self.output_device:
            opened = self._playback.open(preferred_device=self.output_device)
        if not opened:
            opened = self._playback.open()
        if opened:
            self.get_logger().info('Audio playback: PortAudio (requested sr=22050)')
        else:
            self.get_logger().error('No audio output available')

    def init_ros_communication(self):
        self._text_sub = self.create_subscription(
            String, 'tts_text_input', self._on_full_text, 5)

        self._sentence_sub = self.create_subscription(
            String, '/tts_sentence_input', self._on_sentence, 20)
        self._control_sub = self.create_subscription(
            String, '/tts_control', self._on_control, 10)
        self._volume_sub = self.create_subscription(
            String, '/tts_volume_control', self._on_volume_control, 10)
        self._volume_state_pub = self.create_publisher(
            String, '/tts_volume_state',
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self._volume_state_pub.publish(String(data=str(self.volume_percent)))

        self._done_pub = self.create_publisher(String, '/tts_playback_done', 10)
        self._turn_done_pub = self.create_publisher(String, '/tts_turn_playback_done', 10)
        self._pause_state_pub = self.create_publisher(
            String, '/tts_pause_state',
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.get_logger().info(
            'TTS Node started. Waiting for text on /tts_text_input or /tts_sentence_input'
        )

    # ---- PIPELINED STREAMING (synth + play concurrent) ----

    def _init_streaming_pipelined(self):
        """Concurrent synth+play via ZeroCopyRelay for lowest TTFA.

        Pipeline:
          SynthThread: text chunk → Piper.synthesize_stream_raw() → ZeroCopyRelay.produce()
          PlayThread:  ZeroCopyRelay.consume() → AudioPlayback.play_samples()

        These two threads run concurrently:
          - While sentence N+1 is being synthesized, sentence N is playing.
          - TTFA (Time To First Audio) = time to synth the FIRST chunk (~100ms),
            not the FULL sentence.
        """
        self._pcm_queue_capacity = 16
        self._pcm_relay = ZeroCopyRelay(max_frames=self._pcm_queue_capacity, name="tts_pcm")
        self._synth_thread = None
        self._play_thread = None
        self._pipelines_active = False
        self._pipeline_stop = threading.Event()
        self._playback_resume = threading.Event()
        self._playback_resume.set()
        self._text_queue = queue.Queue()
        self._pending_audio = 0
        self._audio_condition = threading.Condition()
        self._stream_failed = False
        self._turn_open = False
        self._active_turn_id = None
        self._suppress_until_start = False
        self._generation = 0
        self._paplay_process = None
        self._paplay_lock = threading.Lock()
        self._piper_voice = None
        # Some Piper Python builds expose synthesize_stream_raw but block on
        # the generator. Keep the deterministic file path as the default;
        # enable raw streaming only after validating the binding on a device.
        # Keep one PiperVoice instance for streamed turns.  Re-spawning the
        # Piper CLI for every sentence repeatedly loads the model on Jetson
        # and can leave the sentinel waiting behind a slow synthesis call.
        # Set MED_AGENT_TTS_STREAM_RAW=0 to use the legacy WAV path.
        raw_stream_setting = os.environ.get('MED_AGENT_TTS_STREAM_RAW', '1').lower()
        self._raw_stream_enabled = raw_stream_setting not in ('0', 'false', 'no', 'off')

        if self.stream_enabled and not self.use_online_tts and self._raw_stream_enabled:
            self._piper_voice = self.model_client.piper_stream_init()

    def _on_sentence(self, msg):
        text = msg.data.strip()
        if not text:
            return

        if text.startswith(_STREAM_STOP_PREFIX):
            turn_id = text[len(_STREAM_STOP_PREFIX):].strip()
            if turn_id and turn_id == self._active_turn_id:
                self._on_control(String(data='stop'))
            return

        if text.startswith(_STREAM_START_PREFIX):
            self._active_turn_id = text[len(_STREAM_START_PREFIX):].strip() or None
            self._suppress_until_start = False
            return
        if self._suppress_until_start:
            return

        turn_id = None
        if text.startswith(_STREAM_END_PREFIX):
            turn_id = text[len(_STREAM_END_PREFIX):].strip() or None
            text = _STREAM_END_SENTINEL
        if text == _STREAM_END_SENTINEL:
            if not self._turn_open:
                return
            self._turn_open = False
            self._active_turn_id = turn_id or self._active_turn_id
            self.get_logger().info('Stream end signal received')
            self._ensure_pipeline_running()
            self._text_queue.put((self._generation,
                f'{_STREAM_END_PREFIX}{turn_id}' if turn_id else _STREAM_END_SENTINEL))
            return

        self.get_logger().info(
            f'TTS chunk: {text[:50]}...' if len(text) > 50
            else f'TTS chunk: {text}'
        )

        self._ensure_pipeline_running()
        self._turn_open = True
        self._text_queue.put((self._generation, text))

    def _on_control(self, msg):
        command = (msg.data or '').strip()
        if command in ('pause', 'resume'):
            if command == 'pause':
                self._playback_resume.clear()
            else:
                self._playback_resume.set()
            with self._paplay_lock:
                process = self._paplay_process
                if process is not None and process.poll() is None:
                    try:
                        os.kill(process.pid, signal.SIGSTOP if command == 'pause' else signal.SIGCONT)
                    except ProcessLookupError:
                        pass
            self._pause_state_pub.publish(String(data=command))
            return
        if command != 'stop':
            return
        self._playback_resume.set()
        self._pause_state_pub.publish(String(data='resume'))
        self._generation += 1
        self._turn_open = False
        self._suppress_until_start = True
        self._stream_failed = False
        while True:
            try:
                self._text_queue.get_nowait()
            except queue.Empty:
                break
        with self._paplay_lock:
            active_paplay = self._paplay_process
        if active_paplay is not None and active_paplay.poll() is None:
            try:
                os.kill(active_paplay.pid, signal.SIGCONT)
            except ProcessLookupError:
                pass
            active_paplay.terminate()
            try:
                active_paplay.wait(timeout=1)
            except subprocess.TimeoutExpired:
                active_paplay.kill()
                active_paplay.wait(timeout=1)
        drained = 0
        while self._pcm_relay.queue_size:
            if self._pcm_relay.consume(timeout_ms=0) is None:
                break
            drained += 1
        with self._audio_condition:
            self._pending_audio = max(0, self._pending_audio - drained)
            self._audio_condition.notify_all()
        self._done_pub.publish(String(data='stopped'))
        if self._active_turn_id:
            self._turn_done_pub.publish(String(data=json.dumps({
                'status': 'stopped', 'turn_id': self._active_turn_id})))
        self._active_turn_id = None

    def _on_volume_control(self, msg):
        value = (msg.data or '').strip()
        if not value.isascii() or not value.isdecimal():
            return
        percent = int(value)
        if not 0 <= percent <= 100:
            return
        self.volume_percent = percent
        self._volume_state_pub.publish(String(data=str(percent)))

    @staticmethod
    def _scale_pcm(pcm, percent):
        if percent == 100:
            return pcm
        if percent == 0:
            return np.zeros_like(pcm)
        return np.clip(np.rint(np.asarray(pcm, dtype=np.float32) *
                              (percent / 100.0)), -32768, 32767).astype(np.int16)

    def _ensure_pipeline_running(self):
        """Start synth+play threads if not already running."""
        if self._synth_thread is None or not self._synth_thread.is_alive():
            self._pipelines_active = True
            self._synth_thread = threading.Thread(
                target=self._synth_worker, daemon=True)
            self._synth_thread.start()

        if self._play_thread is None or not self._play_thread.is_alive():
            self._play_thread = threading.Thread(
                target=self._play_worker, daemon=True)
            self._play_thread.start()

    def _synth_worker(self):
        """Synthesize every queued sentence; finish a turn after playback drains."""
        self.get_logger().info('TTS synth worker started')
        while not self._pipeline_stop.is_set():
            try:
                generation, current = self._text_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if generation != self._generation:
                continue
            is_end = current == _STREAM_END_SENTINEL or current.startswith(_STREAM_END_PREFIX)
            if is_end:
                with self._audio_condition:
                    self._audio_condition.wait_for(
                        lambda: self._pending_audio == 0 or self._pipeline_stop.is_set())
                    result = 'error' if self._stream_failed else 'done'
                    self._stream_failed = False
                if not self._pipeline_stop.is_set():
                    if generation != self._generation:
                        continue
                    turn_id = (current[len(_STREAM_END_PREFIX):]
                               if current.startswith(_STREAM_END_PREFIX) else '')
                    payload = {'status': result}
                    if turn_id:
                        payload['turn_id'] = turn_id
                    self._done_pub.publish(String(data=result))
                    if turn_id:
                        self._turn_done_pub.publish(String(data=json.dumps(payload)))
                    self._active_turn_id = None
                continue
            try:
                self.get_logger().info(f'TTS synth begin: {len(current)} chars')
                if self._piper_voice is not None:
                    stream_synth = getattr(self._piper_voice, 'synthesize_stream_raw', None)
                    if self._raw_stream_enabled and callable(stream_synth):
                        chunks = [np.frombuffer(audio, dtype=np.int16)
                                  for audio in stream_synth(current)]
                        pcm = np.concatenate(chunks) if chunks else None
                    elif callable(getattr(self._piper_voice, 'synthesize', None)):
                        # Some Jetson Piper wheels expose synthesize() but not
                        # synthesize_stream_raw(). Reuse the loaded voice and
                        # avoid spawning the Piper CLI for every sentence.
                        synthesize_wav = getattr(self._piper_voice, 'synthesize_wav', None)
                        if callable(synthesize_wav):
                            wav_buffer = io.BytesIO()
                            with wave.open(wav_buffer, 'wb') as wav_file:
                                wav_file.setnchannels(1)
                                wav_file.setsampwidth(2)
                                wav_file.setframerate(self._piper_voice.config.sample_rate)
                                synthesize_wav(current, wav_file)
                            with wave.open(io.BytesIO(wav_buffer.getvalue()), 'rb') as wav_file:
                                pcm = np.frombuffer(
                                    wav_file.readframes(wav_file.getnframes()),
                                    dtype=np.int16).copy()
                        else:
                            # Older wheels without synthesize_wav fall back
                            # to the established file-based path.
                            fd, fallback_path = tempfile.mkstemp(
                                prefix='tts_fallback_', suffix='.wav',
                                dir=os.path.dirname(self.tts_output_path))
                            os.close(fd)
                            try:
                                os.unlink(fallback_path)
                            except OSError:
                                pass
                            try:
                                self.model_client.voice_synthesis(current, fallback_path)
                                with wave.open(fallback_path, 'rb') as fallback_wav:
                                    pcm = np.frombuffer(
                                        fallback_wav.readframes(fallback_wav.getnframes()),
                                        dtype=np.int16).copy()
                            finally:
                                try:
                                    os.unlink(fallback_path)
                                except OSError:
                                    pass
                    else:
                        pcm = None
                else:
                    # A unique path prevents a second synthesis from replacing
                    # the file while the playback backend is still reading it.
                    fd, sentence_path = tempfile.mkstemp(
                        prefix='tts_', suffix='.wav',
                        dir=os.path.dirname(self.tts_output_path))
                    os.close(fd)
                    # Piper expects to create the output path itself. An
                    # already-existing placeholder can block on Jetson.
                    try:
                        os.unlink(sentence_path)
                    except OSError:
                        pass
                    try:
                        self.model_client.voice_synthesis(current, sentence_path)
                    finally:
                        self.get_logger().debug(f'TTS file generated: {sentence_path}')
                    import wave as wv
                    try:
                        with wv.open(sentence_path, 'rb') as wf:
                            pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).copy()
                    finally:
                        try:
                            os.unlink(sentence_path)
                        except OSError:
                            pass
                if pcm is not None and len(pcm) > 0:
                    if generation != self._generation:
                        continue
                    # ZeroCopyBuffer drops its oldest frame when full. Wait for
                    # playback space so no spoken sentence is discarded.
                    while self._pcm_relay.queue_size >= self._pcm_queue_capacity:
                        if self._pipeline_stop.wait(0.02) or generation != self._generation:
                            break
                    if self._pipeline_stop.is_set():
                        break
                    if generation != self._generation:
                        continue
                    with self._audio_condition:
                        self._pending_audio += 1
                    if not self._pcm_relay.produce(pcm):
                        with self._audio_condition:
                            self._pending_audio -= 1
                            self._stream_failed = True
                            self._audio_condition.notify_all()
                        self.get_logger().error('TTS PCM relay rejected a frame')
                    else:
                        self.get_logger().info(
                            f'Synth: {len(pcm)} samples (queue={self._pcm_relay.queue_size})')
                else:
                    with self._audio_condition:
                        self._stream_failed = True
                    self.get_logger().error('TTS synthesis produced no audio')
            except Exception as e:
                with self._audio_condition:
                    self._stream_failed = True
                self.get_logger().error(f'Synth error: {e}')

        self.get_logger().info('Synth worker stopped')

    def _play_worker(self):
        """Thread: ZeroCopyRelay consume → ALSA mmap / PortAudio play."""
        while not self._pipeline_stop.is_set() or self._pending_audio:
            generation = self._generation
            arr = self._pcm_relay.consume(timeout_ms=200)

            if arr is not None and len(arr) > 0:
                try:
                    while not self._playback_resume.wait(timeout=0.05):
                        if generation != self._generation or self._pipeline_stop.is_set():
                            break
                    if generation != self._generation:
                        continue
                    sr_to_use = 22050
                    output_pcm = self._scale_pcm(arr, self.volume_percent)
                    if self._alsa_mmap and self._alsa_mmap.is_open():
                        written = self._alsa_mmap.write_mmap(output_pcm)
                        if written < 0:
                            raise RuntimeError(f'ALSA mmap write failed ({written})')
                    elif self._paplay:
                        if not self._play_pcm_with_paplay(output_pcm, sr_to_use, generation):
                            raise RuntimeError('PulseAudio paplay playback failed')
                    elif self._playback and self._playback.is_open():
                        if not self._playback.play_samples(output_pcm, sample_rate=sr_to_use):
                            raise RuntimeError('PortAudio rejected PCM playback')
                    else:
                        raise RuntimeError('No audio output available')
                    self.get_logger().info(
                        f'Play: {len(arr)} samples (queue={self._pcm_relay.queue_size})')
                except Exception as e:
                    if generation == self._generation:
                        with self._audio_condition:
                            self._stream_failed = True
                        self.get_logger().error(f'Playback error: {e}')
                finally:
                    with self._audio_condition:
                        self._pending_audio = max(0, self._pending_audio - 1)
                        self._audio_condition.notify_all()

        self.get_logger().info('Play worker stopped')
        self._pipelines_active = False

    def _play_pcm_with_paplay(self, pcm, sample_rate, generation=None):
        """Play one PCM buffer through the active PulseAudio server."""
        fd, path = tempfile.mkstemp(
            prefix='tts_play_', suffix='.wav',
            dir=os.path.dirname(self.tts_output_path))
        os.close(fd)
        try:
            with wave.open(path, 'wb') as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(sample_rate)
                wav_file.writeframes(np.asarray(pcm, dtype=np.int16).tobytes())
            process = subprocess.Popen(
                [self._paplay, path], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
            with self._paplay_lock:
                self._paplay_process = process
                if not self._playback_resume.is_set() and process.poll() is None:
                    os.kill(process.pid, signal.SIGSTOP)
                if generation is not None and generation != self._generation:
                    process.terminate()
            try:
                active_elapsed = 0.0
                previous = time.monotonic()
                timeout = self._paplay_timeout_seconds(len(pcm), sample_rate)
                while process.poll() is None:
                    now = time.monotonic()
                    if self._playback_resume.is_set():
                        active_elapsed += now - previous
                    previous = now
                    if active_elapsed >= timeout:
                        process.terminate()
                        try:
                            process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=2)
                        return False
                    time.sleep(0.05)
                return_code = process.returncode
            finally:
                with self._paplay_lock:
                    if self._paplay_process is process:
                        self._paplay_process = None
            if return_code != 0:
                self.get_logger().warning(
                    f'PulseAudio paplay failed with code {return_code}')
                return False
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            self.get_logger().warning(f'PulseAudio paplay unavailable: {exc}')
            return False
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    @staticmethod
    def _paplay_timeout_seconds(sample_count, sample_rate):
        """Allow playback to finish before treating a PulseAudio call as stuck."""
        if sample_rate <= 0:
            raise ValueError('sample_rate must be positive')
        duration = sample_count / sample_rate
        return max(10.0, duration * 1.25 + 10.0)

    def destroy_node(self):
        self._pipeline_stop.set()
        with self._audio_condition:
            self._audio_condition.notify_all()
        for worker in (self._synth_thread, self._play_thread):
            if worker is not None and worker.is_alive():
                worker.join(timeout=2)
        super().destroy_node()

    # ---- (old streaming methods replaced by pipelined above) ----

    def _init_streaming(self):
        """Legacy streaming init — replaced by _init_streaming_pipelined()."""
        pass

    def _play_wav(self, path):
        """Play WAV file via C++ PortAudio playback."""
        if self._playback is None:
            self.get_logger().info(f'Playback disabled; synthesized WAV retained at {path}')
            return
        if not self._playback.is_open():
            self.get_logger().error('Playback device not open')
            return
        scaled_path = None
        try:
            play_path = path
            if self.volume_percent != 100:
                with wave.open(path, 'rb') as source:
                    params = source.getparams()
                    if params.nchannels != 1 or params.sampwidth != 2:
                        raise ValueError('Legacy volume requires mono 16-bit WAV')
                    pcm = np.frombuffer(source.readframes(params.nframes), dtype=np.int16)
                fd, scaled_path = tempfile.mkstemp(prefix='tts_volume_', suffix='.wav',
                                                   dir=os.path.dirname(self.tts_output_path))
                os.close(fd)
                with wave.open(scaled_path, 'wb') as target:
                    target.setparams(params)
                    target.writeframes(self._scale_pcm(pcm, self.volume_percent).tobytes())
                play_path = scaled_path
            self._playback.play_wav_file(play_path)
            self.get_logger().info('Playback finished')
        except Exception as e:
            self.get_logger().error(f'Error playing audio: {e}')
        finally:
            if scaled_path:
                try:
                    os.unlink(scaled_path)
                except OSError:
                    pass

    # ---- Legacy (full-text, kept for backward compat) ----

    def _on_full_text(self, msg):
        if self.stream_enabled:
            self._suppress_until_start = False
            # Keep the legacy topic compatible with the same ordered pipeline.
            # Long health/vision feedback must not be silently discarded.
            self._on_sentence(msg)
            self._on_sentence(String(data=_STREAM_END_SENTINEL))
            return

        user_input = msg.data
        self.get_logger().info(f'Legacy TTS received: {user_input}')
        try:
            self.model_client.voice_synthesis(user_input, self.tts_output_path)
            self._play_wav(self.tts_output_path)
            self._done_pub.publish(String(data="done"))
        except Exception as e:
            self.get_logger().error(f'TTS processing error: {e}')


def main(args=None):
    rclpy.init(args=args)
    node = TTSNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        node.get_logger().info('KeyboardInterrupt received, shutting down')
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
