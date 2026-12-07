"""Measure deployed WebRTC suppression on deterministic noisy synthetic speech."""

import audioop
import json
from pathlib import Path
import subprocess
import tempfile
import wave

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
TEST = Path(__file__).resolve().parent
RESULT = TEST / "jetson_noise_suppression_result.json"


def rms(samples):
    return float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))


def main():
    library = ROOT / "install" / "med_agent_cpp" / "lib"
    source = TEST / "jetson_tts_asr_sentence.wav"
    with wave.open(str(source), "rb") as wav:
        assert wav.getnchannels() == 1 and wav.getsampwidth() == 2
        clean, _ = audioop.ratecv(wav.readframes(wav.getnframes()), 2, 1,
                                  wav.getframerate(), 16000, None)
    speech = np.frombuffer(clean, dtype="<i2")
    rng = np.random.default_rng(20261204)
    lead = 16000 * 2
    tail = 16000
    clean_pcm = np.concatenate((np.zeros(lead, dtype=np.int16), speech,
                                np.zeros(tail, dtype=np.int16)))
    pad = (-len(clean_pcm)) % 160
    clean_pcm = np.pad(clean_pcm, (0, pad))
    noise = rng.normal(0, 1250, len(clean_pcm))
    noisy = np.clip(clean_pcm.astype(np.float64) + noise, -32768, 32767).astype("<i2")

    with tempfile.TemporaryDirectory(prefix="med-agent-ns-") as directory:
        binary = Path(directory) / "noise_suppressor_pcm_probe"
        subprocess.run([
            "g++", "-std=c++17", "-O2", "-I",
            str(ROOT / "src" / "med_agent_cpp" / "include"),
            str(TEST / "noise_suppressor_pcm_probe.cpp"),
            "-L", str(library), f"-Wl,-rpath,{library}",
            "-lmed_agent_cpp_core", "-o", str(binary),
        ], check=True, timeout=30)
        run = subprocess.run([str(binary)], input=noisy.tobytes(),
                             capture_output=True, check=True, timeout=30)
    filtered = np.frombuffer(run.stdout, dtype="<i2")
    assert len(filtered) == len(noisy)
    segment = slice(16000, lead)
    input_noise = rms(noisy[segment])
    output_noise = rms(filtered[segment])
    speech_rms = rms(filtered[lead:lead + len(speech)])
    result = {
        "device": "192.168.0.100",
        "algorithm": "WebRTC AudioProcessing noise suppression, moderate level",
        "input": "Piper speech with seeded additive white noise and 2 s noise preroll",
        "sample_rate_hz": 16000,
        "input_noise_rms": round(input_noise, 2),
        "output_noise_rms": round(output_noise, 2),
        "attenuation_db": round(20 * np.log10(input_noise / max(output_noise, 1)), 2),
        "output_speech_rms": round(speech_rms, 2),
        "passed": bool(output_noise < input_noise * 0.7 and speech_rms > 300),
        "scope": "Deterministic synthetic stationary noise; no physical microphone or recognition accuracy estimate",
    }
    RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("JETSON_NOISE_SUPPRESSION=" + json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
