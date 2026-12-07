"""Feed the Piper WAV to the production C++ VoskEngine without a microphone."""

import audioop
import json
from pathlib import Path
import subprocess
import tempfile
import wave


ROOT = Path(__file__).resolve().parents[1]
TEST = Path(__file__).resolve().parent
MODEL = Path(
    "/home/jetson/mydata/projects/aibot_project/aibot/asr/data_vosk/"
    "vosk-model-small-cn-0.22"
)


def main():
    library = ROOT / "install" / "med_agent_cpp" / "lib"
    with tempfile.TemporaryDirectory(prefix="med-agent-cpp-asr-") as temp:
        binary = Path(temp) / "asr_cpp_pcm_probe"
        subprocess.run([
            "g++", "-std=c++17", "-O2",
            "-I", str(ROOT / "src" / "med_agent_cpp" / "include"),
            str(TEST / "asr_cpp_pcm_probe.cpp"),
            "-L", str(library), f"-Wl,-rpath,{library}",
            "-lmed_agent_cpp_core", "-o", str(binary),
        ], check=True, timeout=30)
        with wave.open(str(TEST / "jetson_tts_asr_sentence.wav"), "rb") as wav_file:
            frames = wav_file.readframes(wav_file.getnframes())
            pcm, _ = audioop.ratecv(
                frames, 2, wav_file.getnchannels(),
                wav_file.getframerate(), 16000, None)
        process = subprocess.run(
            [str(binary), str(MODEL)], input=pcm, capture_output=True,
            check=True, timeout=30)
    result = json.loads(process.stdout.decode("utf-8"))
    text = result.get("text", "")
    report = {
        "device": "192.168.0.100",
        "engine": "med_agent_cpp::VoskEngine",
        "input": "Piper generated WAV, resampled in memory to 16 kHz PCM",
        "recognized_text": text,
        "passed": bool(text and "星期三" in text.replace(" ", "")),
        "scope": "Production C++ ASR engine with synthetic PCM; no microphone capture",
    }
    TEST.joinpath("jetson_cpp_asr_loopback_result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False))
    if not text or "星期三" not in text.replace(" ", ""):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
