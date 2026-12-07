"""Zero-copy integration helpers — wire C++ ZeroCopyBuffer into ROS2 nodes.

Provides clean Python wrappers that integrate the C++ ZeroCopyBuffer with
the existing ROS2 agent_node and tts_node pipelines.

Key benefits:
  - Agent → TTS PCM pipeline: numpy stays in C++ memory (OWNDATA=False)
  - Eliminates Python list(deque) + numpy.concatenate overhead
  - Thread-safe producer/consumer with ZeroCopyBuffer's built-in ring buffer

Usage in agent_node.py:
    from utils.zero_copy_integration import create_tts_relay, publish_to_relay

    self.tts_relay = create_tts_relay(max_frames=8)
    # ... in _on_asr, after LLM generates response ...
    publish_to_relay(self.tts_relay, tts_pcm_numpy)

Usage in tts_node.py:
    from utils.zero_copy_integration import consume_from_relay

    arr = consume_from_relay(self.relay, timeout_ms=500)
    if arr is not None:
        self._playback.play_samples(arr, sample_rate=sr)
"""

import threading
import time
from typing import Optional

import numpy as np
from med_agent_cpp import ZeroCopyBuffer


class ZeroCopyRelay:
    """Thread-safe producer-consumer bridge backed by C++ ZeroCopyBuffer.

    This replaces Python deque + Lock patterns with a C++ ring buffer
    that supports zero-copy numpy access (numpy array buffer = C++ memory).
    """

    def __init__(self, max_frames: int = 8, name: str = "relay"):
        self._buf = ZeroCopyBuffer(max_frames=max_frames)
        self._name = name
        self._produced = 0
        self._consumed = 0
        self._lock = threading.Lock()

    @property
    def buffer(self) -> ZeroCopyBuffer:
        return self._buf

    @property
    def produced(self) -> int:
        with self._lock: return self._produced

    @property
    def consumed(self) -> int:
        with self._lock: return self._consumed

    @property
    def queue_size(self) -> int:
        return self._buf.queue_size

    def produce(self, samples: np.ndarray) -> bool:
        """Write int16 PCM numpy array into the zero-copy ring buffer."""
        if samples.dtype != np.int16:
            samples = samples.astype(np.int16)
        try:
            self._buf.produce(samples)
            with self._lock:
                self._produced += 1
            return True
        except Exception:
            return False

    def consume(self, timeout_ms: int = 500) -> Optional[np.ndarray]:
        """Read next PCM frame as zero-copy numpy int16 array (OWNDATA=False)."""
        arr = self._buf.consume_as_numpy(timeout_ms=timeout_ms)
        if arr is not None:
            with self._lock:
                self._consumed += 1
        return arr

    @property
    def stats(self) -> dict:
        return {
            "name": self._name,
            "produced": self._produced,
            "consumed": self._consumed,
            "queue_size": self._buf.queue_size,
            "c_produced": self._buf.produced_count,
            "c_consumed": self._buf.consumed_count,
        }


def create_audio_relay(max_frames: int = 8) -> ZeroCopyRelay:
    """Create a relay for PCM audio between Agent and TTS."""
    return ZeroCopyRelay(max_frames=max_frames, name="audio_pcm")


def produce_pcm(relay: ZeroCopyRelay, samples: np.ndarray) -> bool:
    """Produce PCM samples into relay. Call from Agent or LLM node."""
    return relay.produce(samples)


def consume_pcm(relay: ZeroCopyRelay, timeout_ms: int = 500) -> Optional[np.ndarray]:
    """Consume PCM samples from relay. Call from TTS playback thread."""
    return relay.consume(timeout_ms=timeout_ms)
