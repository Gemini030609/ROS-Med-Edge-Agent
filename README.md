# ROS Med Edge Agent

端侧医疗对话 Agent 的 ROS 2 工作空间。它在边缘设备上完成语音、检索、路由和界面控制，复杂推理可以交给云端模型。

A ROS 2 workspace for an on-device medical dialogue agent. Speech, retrieval, routing, and the user interface run on the edge device. Heavier reasoning can be handed to a cloud model.

学习 ROS 时先读 `docs/ros-learning-map.md`。后续 Agent 从 `AGENTS.md` 进入同一份记录。

For ROS learning, start with `docs/ros-learning-map.md`. Other agents enter through `AGENTS.md`.

## 工作空间 / Workspace

| 路径 Path | 内容 Contents |
| --- | --- |
| `src/med_agent` | Python 节点：对话、检索、健康分析、TTS、Web 界面。Python nodes for dialogue, retrieval, health analysis, TTS, and the web UI. |
| `src/med_agent_cpp` | C++ 节点：采集、降噪、Vosk 语音识别、打断策略。C++ nodes for capture, noise suppression, Vosk speech recognition, and barge-in policy. |
| `src/interfaces` | 自定义 ROS 消息与服务。Custom ROS messages and services. |
| `scripts/` | 宿主机开发启动、llama 服务和交叉编译脚本。Host dev startup, llama server, and cross-compile scripts. |
| `docs/` | 语音交互说明。Voice-interaction notes. |
| `test/` | 单元测试与设备探测脚本。Unit tests and device probe scripts. |

模型权重不在这个仓库里。配置里的 `src/med_agent/MODELS`（`asr/`、`tts/`）需要单独准备。`build/`、`install/`、`log/` 和虚拟环境也不会提交。

Model weights are not in this repository. Place ASR and TTS models under `src/med_agent/MODELS` yourself. Build trees, logs, and the virtual environment are gitignored.

## 宿主机开发 / Host development

在 PC 或 WSL 上可以先跑打字对话、路由、隐私边界和 Web 控制端，不需要本地 llama、麦克风或扬声器。

On a PC or WSL you can run typed dialogue, routing, the privacy boundary, and the web console without a local llama server, microphone, or speaker.

```bash
cd med-agent_ws
cp .env.example .env          # 填入 DEEPSEEK_API_KEY / set DEEPSEEK_API_KEY
chmod +x scripts/start_dev_mode.sh
./scripts/start_dev_mode.sh
```

- 控制端 Control UI: `http://127.0.0.1:8080/`
- 大屏 Kiosk: `http://127.0.0.1:8080/kiosk?scene=clinic_kiosk`

对应启动文件是 `ros2 launch med_agent med_agent_host.launch.py`，配置是 `src/med_agent/config/med_agent_host_dev.yaml`。不要在 x86 宿主机上启用 Jetson 的 `aarch64` 虚拟环境。

The launch file is `ros2 launch med_agent med_agent_host.launch.py`. The config is `src/med_agent/config/med_agent_host_dev.yaml`. Do not activate the Jetson `aarch64` virtual environment on an x86 host.

## 边缘设备 / Edge device

在 Jetson 一类设备上，先拉起本地推理服务，再按语音配置启动整套节点。

On a Jetson-class device, start the local inference server, then launch the full stack with the voice profile.

```bash
./scripts/start_llama_server.sh
ros2 launch med_agent med_agent.launch.py profile:=voice
```

C++ 语音包依赖 ROS 2、PortAudio、Vosk 和 WebRTC Audio Processing。交叉编译说明见 `CROSS_COMPILE_GUIDE.md` 和 `Dockerfile.cross`。

The C++ speech package expects ROS 2, PortAudio, Vosk, and WebRTC Audio Processing. See `CROSS_COMPILE_GUIDE.md` and `Dockerfile.cross` for cross-compilation.

## 自测 / Self-check

```bash
PYTHONPATH=src/med_agent python3 test/test_edge_agent_selfcheck.py
```

密钥只放在本地 `.env` 或环境变量里。仓库里的 `.env.example` 只有占位符。

Keep API keys in a local `.env` or in the environment. `.env.example` contains placeholders only.
