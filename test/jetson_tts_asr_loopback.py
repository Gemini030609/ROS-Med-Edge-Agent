"""Synthesize one sentence on Jetson and decode the WAV with local Vosk."""

import audioop
import json
import re
from pathlib import Path
import sys
import time
import wave

from vosk import KaldiRecognizer, Model, SetLogLevel

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))
from utils.large_model_interface import ModelInterface


SENTENCE = "你好，今天是星期三。"
ROOT = Path(__file__).resolve().parent
WAV_PATH = ROOT / "jetson_tts_asr_sentence.wav"
MODEL_PATH = Path(
    "/home/jetson/mydata/projects/aibot_project/aibot/asr/data_vosk/"
    "vosk-model-small-cn-0.22"
)


def main():
    client = ModelInterface()
    client.tts_model_init("local", "zh")
    voice = client.piper_stream_init()
    synthesize = (getattr(voice, "synthesize_wav", None)
                  or getattr(voice, "synthesize", None))
    if not callable(synthesize):
        raise RuntimeError("Piper WAV synthesis unavailable")
    started = time.monotonic()
    with wave.open(str(WAV_PATH), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(voice.config.sample_rate)
        synthesize(SENTENCE, wav_file)
    synthesis_ms = round((time.monotonic() - started) * 1000, 2)

    with wave.open(str(WAV_PATH), "rb") as wav_file:
        rate = wav_file.getframerate()
        frames = wav_file.readframes(wav_file.getnframes())
    peak = audioop.max(frames, 2)
    rms = audioop.rms(frames, 2)
    if not frames or peak == 0:
        raise RuntimeError("TTS produced silent audio")
    pcm16, _ = audioop.ratecv(frames, 2, 1, rate, 16000, None)

    SetLogLevel(-1)
    recognizer = KaldiRecognizer(Model(str(MODEL_PATH)), 16000)
    recognized = []
    started = time.monotonic()
    for offset in range(0, len(pcm16), 8000):
        if recognizer.AcceptWaveform(pcm16[offset:offset + 8000]):
            recognized.append(json.loads(recognizer.Result()).get("text", ""))
    recognized.append(json.loads(recognizer.FinalResult()).get("text", ""))
    text = " ".join(part for part in recognized if part).strip()
    result = {
        "type": "synthetic_audio_loopback",
        "sentence": SENTENCE,
        "asr_exact_match": re.sub(r"\W", "", text) == re.sub(r"\W", "", SENTENCE),
        "tts_engine": "Piper zh_CN-huayan-medium",
        "asr_engine": "Vosk small-cn-0.22",
        "wav_file": WAV_PATH.name,
        "wav_bytes": WAV_PATH.stat().st_size,
        "sample_rate_hz": rate,
        "peak": peak,
        "rms": rms,
        "synthesis_ms": synthesis_ms,
        "asr_ms": round((time.monotonic() - started) * 1000, 2),
        "recognized_text": text,
        "has_recognition": bool(text),
        "scope": "Generated audio fed directly to Vosk; not a microphone or loudspeaker test",
    }
    ROOT.joinpath("jetson_tts_asr_loopback_result_current.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False))
    if not text:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
