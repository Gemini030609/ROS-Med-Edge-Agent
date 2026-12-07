"""Measure an isolated llama-server deep-idle stop and cold wake on Jetson."""

import json
import os
from pathlib import Path
import platform
import time
from urllib.request import Request, urlopen

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.power_policy import LlamaServerManager, PowerMode, PowerPolicy


ROOT = Path(__file__).resolve().parents[1]
PORT = 19102
MODEL = "Qwen3.5-4B-UD-Q4_K_XL"


def model_ids():
    with urlopen(f"http://127.0.0.1:{PORT}/v1/models", timeout=5) as response:
        data = json.load(response)
    return [item.get("id", "") for item in data.get("data", [])]


def infer():
    payload = json.dumps({
        "model": MODEL,
        "messages": [{"role": "user", "content": "请只回答：测试成功。"}],
        "max_tokens": 64,
        "chat_template_kwargs": {"enable_thinking": False},
        "stream": False,
    }).encode("utf-8")
    request = Request(f"http://127.0.0.1:{PORT}/v1/chat/completions",
                      data=payload, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=60) as response:
        result = json.load(response)
    return (result.get("choices") or [{}])[0].get("message", {}).get("content", "")


def main():
    os.environ.pop("LLAMA_MODEL", None)
    os.environ.pop("N_GPU_LAYERS", None)
    os.environ.pop("CTX_SIZE", None)
    os.environ["MED_AGENT_CPU_AFFINITY"] = "0"
    manager = LlamaServerManager(port=PORT, workspace_root=str(ROOT))
    if manager.is_running() or manager._pid_hint():
        raise SystemExit(f"isolated port {PORT} is already occupied")
    result = {
        "device": platform.node(),
        "architecture": platform.machine(),
        "test": "real isolated Qwen llama-server start, power idle stop, cold wake and inference",
        "port": PORT,
        "model_requested": MODEL,
        "gpu_layers": 99,
        "context_tokens": 2048,
        "scope": "Separate test port and short prompt; no operating-system suspend or wattmeter",
    }
    launched = False
    try:
        started = time.monotonic()
        launched = manager.start_async()
        result["initial_ready"] = launched and manager.wait_until_ready(timeout_sec=75)
        result["initial_start_ms"] = round((time.monotonic() - started) * 1000, 2)
        if not result["initial_ready"]:
            raise RuntimeError("initial llama-server failed to become ready")
        result["model_ids"] = model_ids()
        policy = PowerPolicy(deep_idle_sec=0, llama=manager, stop_llama=True)
        policy._last_activity = time.time() - 2
        idle = policy.tick("idle", False) or {}
        result["idle_event"] = idle.get("event")
        result["idle_stopped"] = idle.get("llama_stopped") and not manager.is_running()
        started = time.monotonic()
        wake = policy.touch("test_asr") or {}
        result["wake_event"] = wake.get("event")
        result["wake_dispatched"] = wake.get("llama_starting")
        result["wake_ready"] = manager.wait_until_ready(timeout_sec=75)
        result["wake_ready_ms"] = round((time.monotonic() - started) * 1000, 2)
        result["final_power_mode"] = policy.mode
        if result["wake_ready"]:
            result["answer_excerpt"] = infer()[:100]
            result["answer_present"] = bool(result["answer_excerpt"].strip())
        else:
            result["answer_present"] = False
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        result["test_server_stopped_after_run"] = manager.stop() if launched else True
        result["test_port_closed_after_run"] = not manager.is_running()
    result["passed"] = bool(
        result.get("initial_ready")
        and any(MODEL in model for model in result.get("model_ids", []))
        and result.get("idle_event") == "enter_deep_idle"
        and result.get("idle_stopped")
        and result.get("wake_event") == "wake"
        and result.get("wake_dispatched")
        and result.get("wake_ready")
        and result.get("final_power_mode") == PowerMode.ACTIVE
        and result.get("answer_present")
        and result.get("test_server_stopped_after_run")
        and result.get("test_port_closed_after_run")
    )
    Path(__file__).with_name("jetson_real_power_cycle_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("REAL_POWER_RESULT=" + json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
