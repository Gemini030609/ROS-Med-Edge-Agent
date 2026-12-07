# med-agent — 快速日常启动说明

## 宿主机开发（推荐先做）

在 PC / WSL 上跑**基础功能**（打字对话、小脑双环、路由/隐私/端云状态、Web 控制权、大屏 kiosk），**不需要**本地 llama、ASR、TTS。

```bash
cd med-agent_ws
export DEEPSEEK_API_KEY=sk-...    # 或 cp .env.example .env 后编辑
chmod +x scripts/start_dev_mode.sh
./scripts/start_dev_mode.sh
```

浏览器：

- 控制端：`http://127.0.0.1:8080/`
- 大屏：`http://127.0.0.1:8080/kiosk?scene=clinic_kiosk`

配置：`src/med_agent/config/med_agent_host_dev.yaml`  
Launch：`ros2 launch med_agent med_agent_host.launch.py`

注意：不要用 `med-agent/bin/activate`（Jetson 上是 aarch64，在 x86 宿主机会报错），脚本已自动用系统 `python3`。

## Jetson / 边缘设备（后续）

```bash
./scripts/start_llama_server.sh
ros2 launch med_agent med_agent.launch.py profile:=voice
```

## 自测

```bash
PYTHONPATH=src/med_agent python3 test/test_edge_agent_selfcheck.py
```
