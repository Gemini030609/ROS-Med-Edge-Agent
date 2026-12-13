"""TTS completion events require a spoken turn."""

import queue
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from med_agent.tts_node import TTSNode


class TtsTurnBoundaryTests(unittest.TestCase):
    def test_long_full_text_uses_pipeline_without_length_drop(self):
        received = []
        fake = SimpleNamespace(stream_enabled=True,
                               _on_sentence=lambda msg: received.append(msg.data))
        text = "健康提醒，请及时复测并咨询医生。" * 5
        TTSNode._on_full_text(fake, SimpleNamespace(data=text))
        self.assertEqual(received, [text, "__STREAM_END__"])

    def test_synth_waits_for_pcm_space_without_losing_sentences(self):
        frames = queue.Queue(maxsize=2)
        produced = []
        completed = []

        class Relay:
            @property
            def queue_size(self):
                return frames.qsize()

            def produce(self, pcm):
                frames.put_nowait(pcm)
                produced.append(int(pcm[0]))
                return True

        fake = SimpleNamespace(
            _pipeline_stop=threading.Event(),
            _text_queue=queue.Queue(),
            _audio_condition=threading.Condition(),
            _pending_audio=0,
            _stream_failed=False,
            _piper_voice=SimpleNamespace(synthesize_stream_raw=lambda text: [
                np.array([ord(text)], dtype=np.int16).tobytes()]),
            _raw_stream_enabled=True,
            _pcm_relay=Relay(),
            _pcm_queue_capacity=2,
            _generation=0,
            _done_pub=SimpleNamespace(publish=lambda message: completed.append(message.data)),
            get_logger=lambda: SimpleNamespace(info=lambda _: None, error=lambda _: None),
        )
        for text in ("A", "B", "C", "__STREAM_END__"):
            fake._text_queue.put((0, text))
        worker = threading.Thread(target=TTSNode._synth_worker, args=(fake,), daemon=True)
        worker.start()

        def take_frame():
            pcm = frames.get(timeout=2)
            with fake._audio_condition:
                fake._pending_audio -= 1
                fake._audio_condition.notify_all()
            return int(pcm[0])

        try:
            deadline = time.monotonic() + 2
            while frames.qsize() < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(frames.qsize(), 2)
            played = [take_frame()]
            deadline = time.monotonic() + 2
            while len(produced) < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(produced), 3)
            played.extend((take_frame(), take_frame()))
            deadline = time.monotonic() + 2
            while not completed and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(produced, [65, 66, 67])
            self.assertEqual(played, produced)
            self.assertEqual(completed, ["done"])
        finally:
            fake._pipeline_stop.set()
            with fake._audio_condition:
                fake._audio_condition.notify_all()
            worker.join(timeout=2)

    def test_paplay_timeout_covers_long_pcm(self):
        timeout = TTSNode._paplay_timeout_seconds(743936, 22050)
        self.assertGreater(timeout, 743936 / 22050)
        self.assertGreater(timeout, 20)

    def test_failed_paplay_does_not_replay_with_portaudio(self):
        stop = threading.Event()
        stop.set()
        playback = Mock()
        playback.is_open.return_value = True
        pcm = np.array([1], dtype=np.int16)
        relay = SimpleNamespace(consume=lambda timeout_ms: pcm, queue_size=0)
        fake = SimpleNamespace(
            _pipeline_stop=stop,
            _pending_audio=1,
            _pcm_relay=relay,
            _alsa_mmap=None,
            _paplay="paplay",
            _play_pcm_with_paplay=lambda samples, rate, generation: False,
            _generation=0,
            _playback=playback,
            _audio_condition=threading.Condition(),
            _stream_failed=False,
            get_logger=lambda: SimpleNamespace(info=lambda _: None, error=lambda _: None),
        )
        TTSNode._play_worker(fake)
        self.assertEqual(fake._pending_audio, 0)
        self.assertTrue(fake._stream_failed)
        playback.play_samples.assert_not_called()

    def test_orphan_end_does_not_queue_completion(self):
        queued = queue.Queue()
        fake = SimpleNamespace(
            _turn_open=False,
            _suppress_until_start=False,
            _generation=0,
            _active_turn_id=None,
            _text_queue=queued,
            _ensure_pipeline_running=lambda: None,
            get_logger=lambda: SimpleNamespace(info=lambda _: None),
        )
        TTSNode._on_sentence(fake, SimpleNamespace(data="__STREAM_END__"))
        self.assertTrue(queued.empty())

        TTSNode._on_sentence(fake, SimpleNamespace(data="请告诉我具体时间。"))
        TTSNode._on_sentence(fake, SimpleNamespace(data="__STREAM_END__"))
        TTSNode._on_sentence(fake, SimpleNamespace(data="__STREAM_END__"))
        self.assertEqual([queued.get_nowait(), queued.get_nowait()],
                         [(0, "请告诉我具体时间。"), (0, "__STREAM_END__")])
        self.assertTrue(queued.empty())


if __name__ == "__main__":
    unittest.main()
