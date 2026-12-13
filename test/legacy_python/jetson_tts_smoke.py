"""Generate and inspect a short Piper WAV without playing it."""

import json
import os
import wave

import numpy as np

from utils.large_model_interface import ModelInterface


def main():
    output = "/tmp/med-agent-tts-smoke/tts.wav"
    model = ModelInterface()
    model.init_language("zh")
    model.tts_model_init("local", "zh")
    if not model.tts_model or not os.path.isfile(model.tts_model):
        raise RuntimeError("Local Piper model is unavailable")
    model.voice_synthesis("你好，请保持光线充足。", output)
    with wave.open(output, "rb") as wav:
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
        result = {
            "backend": "piper",
            "sample_rate": wav.getframerate(),
            "frames": wav.getnframes(),
            "duration_sec": round(wav.getnframes() / wav.getframerate(), 2),
            "rms": round(float(np.sqrt(np.mean(samples.astype(np.float64) ** 2))), 2),
            "peak": int(np.max(np.abs(samples.astype(np.int32)))),
        }
    print(json.dumps(result))
    os.unlink(output)
    if result["rms"] <= 0 or result["frames"] <= 0:
        raise RuntimeError("Generated audio is silent")


if __name__ == "__main__":
    main()
