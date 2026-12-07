"""Check one-model-at-a-time llama.cpp routing for text and image turns."""

import base64
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time

import requests


ROOT = Path(__file__).resolve().parents[1]
BIN = Path.home() / "Desktop/llama.cpp-master-new/build/bin/llama-server"
PRESET = Path(__file__).with_name("jetson_model_router_probe.ini")
IMAGE = Path(__file__).with_name("skin_positive_public_demo.jpg")
OUTPUT = Path(__file__).with_name("jetson_model_router_probe_result.json")
PORT = 19108
BASE = f"http://127.0.0.1:{PORT}"


def available_memory_mb():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return round(int(line.split()[1]) / 1024, 1)
    return None


def generate(model, content, max_tokens):
    started = time.monotonic()
    response = requests.post(
        BASE + "/v1/chat/completions",
        json={
            "model": model,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": max_tokens,
            "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False},
        },
        timeout=150,
    )
    response.raise_for_status()
    payload = response.json()
    answer = payload["choices"][0]["message"]["content"] or ""
    return {
        "model": model,
        "answer_present": bool(answer.strip()),
        "answer_excerpt": answer[:160],
        "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
        "memory_available_mb": available_memory_mb(),
    }


def main():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", PORT))
    result = {
        "device": "192.168.0.100",
        "test": "llama.cpp router with models-max=1, Qwen text and MedGemma Q4 image",
        "port": PORT,
        "preset": str(PRESET),
        "scope": "Sequential synthetic text and public nonclinical image requests; routing, memory and availability only",
    }
    with tempfile.TemporaryDirectory(prefix="med-agent-router-probe-") as temp:
        log_path = Path(temp) / "server.log"
        with log_path.open("w", encoding="utf-8") as log:
            server = subprocess.Popen(
                [str(BIN), "--models-preset", str(PRESET), "--models-max", "1",
                 "--host", "127.0.0.1", "--port", str(PORT), "--no-webui"],
                stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline:
                    if server.poll() is not None:
                        raise RuntimeError(f"router exited early with code {server.returncode}")
                    try:
                        if requests.get(BASE + "/models", timeout=2).ok:
                            break
                    except requests.RequestException:
                        pass
                    time.sleep(0.5)
                else:
                    raise RuntimeError("router did not become ready")

                result["initial_memory_available_mb"] = available_memory_mb()
                result["first_text"] = generate(
                    "Qwen3.5-4B-UD-Q4_K_XL", "请用中文回答：你好。", 64)
                image_b64 = base64.b64encode(IMAGE.read_bytes()).decode("ascii")
                result["image"] = generate("medgemma-vision", [
                    {"type": "text", "text": "请用一句话描述画面，不要诊断。"},
                    {"type": "image_url", "image_url": {
                        "url": "data:image/jpeg;base64," + image_b64}},
                ], 80)
                result["second_text"] = generate(
                    "Qwen3.5-4B-UD-Q4_K_XL", "请只回答：收到。", 64)
            except Exception as exc:
                result["error"] = f"{type(exc).__name__}: {exc}"
                result["server_log_tail"] = "\n".join(
                    log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-35:])
            finally:
                server.terminate()
                try:
                    server.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=10)
                result["server_stopped"] = server.poll() is not None

    result["passed"] = bool(
        result.get("server_stopped")
        and all(result.get(key, {}).get("answer_present")
                for key in ("first_text", "image", "second_text"))
    )
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("ROUTER_PROBE=" + json.dumps({
        key: result.get(key) for key in
        ("passed", "error", "initial_memory_available_mb", "first_text", "image", "second_text", "server_stopped")
    }, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
