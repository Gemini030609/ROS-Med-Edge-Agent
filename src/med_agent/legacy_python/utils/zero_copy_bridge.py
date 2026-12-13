"""Zero-copy bridge helper — integrates C++ ZeroCopyBuffer with ROS2 nodes.

Pattern:
    C++ ASR → DDS → Python callback → ZeroCopyBuffer.produce()
    Python → ZeroCopyBuffer.consume_as_numpy() → numpy PCM

And the reverse:
    Python → ZeroCopyBuffer.produce(numpy)
    C++ AudioPlayback → ZeroCopyBuffer.consume_as_numpy() → PortAudio

This eliminates the "numpy → DDS serialization → bytes" copy for audio data
flowing between Python agent and C++ audio nodes within the same process.
"""

import threading
import time
from typing import Optional

import numpy as np
from med_agent_cpp import ZeroCopyBuffer


class ZeroCopyRelay:
    """Wraps ZeroCopyBuffer for ROS2 node integration.

    Producer side (C++ or Python thread):
        relay = ZeroCopyRelay(max_frames=8)
        # ... when audio PCM arrives ...
        relay.produce(samples_numpy)

    Consumer side (Agent/TTS, on same process):
        arr = relay.consume(timeout_ms=500)
        # arr is numpy int16, zero-copy, OWNDATA=False
        process(arr)
    """

    def __init__(self, max_frames: int = 8, name: str = "zcb"):
        self._buf = ZeroCopyBuffer(max_frames=max_frames)
        self._name = name
        self._stats = {"produced": 0, "consumed": 0, "dropped": 0}
        self._lock = threading.Lock()

    @property
    def buffer(self) -> ZeroCopyBuffer:
        return self._buf

    def produce(self, samples: np.ndarray) -> bool:
        """Write PCM samples (int16 numpy array) into the zero-copy buffer.
        Returns False if buffer is full (frame dropped).
        """
        if samples.dtype != np.int16:
            samples = samples.astype(np.int16)
        try:
            self._buf.produce(samples)
            with self._lock:
                self._stats["produced"] += 1
            return True
        except Exception:
            with self._lock:
                self._stats["dropped"] += 1
            return False

    def consume(self, timeout_ms: int = 500) -> Optional[np.ndarray]:
        """Read latest PCM frame as numpy int16 array (zero-copy).
        Returns None on timeout.
        """
        arr = self._buf.consume_as_numpy(timeout_ms=timeout_ms)
        if arr is not None:
            with self._lock:
                self._stats["consumed"] += 1
        return arr

    def make_ros_callback(self):
        """Returns a lambda suitable for ROS2 subscription callback.
        Use: sub = node.create_subscription(UInt8MultiArray, '/raw_pcm',
                 qos, self.relay.make_ros_callback())
        """
        def callback(msg):
            # msg.data is list[int], but we need int16 bytes
            # This handles std_msgs/UInt8MultiArray
            raw = bytes(msg.data)
            samples = np.frombuffer(raw, dtype=np.int16).copy()
            self.produce(samples)
        return callback

    @property
    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)
