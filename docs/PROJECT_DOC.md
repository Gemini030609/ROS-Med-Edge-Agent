# Med-Agent：边缘医疗语音助手

> Jetson Orin Nano 全离线运行 | 语音交互 | 慢病管理 | Agent 调度 | OTA 热更新
> 最后更新：2026-05-19

---

## 一、项目定位

在 NVIDIA Jetson Orin Nano (8GB) 上运行的全离线个人健康智能体。通过语音对话帮助慢病管理（血压/血糖/睡眠等），支持皮肤拍照分析、体征追踪、个性化健康建议，具备长期记忆与 RAG 知识增强能力。

**核心原则：全离线、隐私本地化、ROS2 模块化。**

---

## 二、硬件与依赖

| 层级 | 选型 |
|------|------|
| 设备 | Jetson Orin Nano Super (8GB), SM 8.7, CUDA 12.6 |
| OS | Ubuntu 22.04 / JetPack 6.x, Linux 5.15 |
| ROS2 | Humble |
| Python | 3.10 (venv: `med-agent/`) |
| 摄像头 | Sony IMX219 CSI, /dev/video0 |
| 麦克风 | USB 麦克风 |
| 扬声器 | USB 声卡 |
| LLM 引擎 | llama.cpp (CUDA, FP8 KV Cache) |
| LLM 模型 | MedGemma 1.5-4B (Q4_K_S, ~2.3GB) + mmproj-BF16.gguf (812MB) |
| ASR | SenseVoiceSmall (FunASR) |
| TTS | Piper TTS (zh_CN-huayan-medium, ONNX) |
| RAG 向量库 | Milvus Lite (384维, COSINE) |

---

## 三、系统架构

```
┌──────────────────────────────────────────────────────────────┐
│  用户  ──语音──►  ASR Node (SenseVoiceSmall)                 │
│  用户  ◄──语音──  TTS Node (Piper ONNX)                      │
└──────────────────────────────────────────────────────────────┘
        │                                          ▲
        ▼                                          │
┌──────────────────────────────────────────────────────────────┐
│              AgentNode（中央调度器）                           │
│                                                              │
│  AgentCore:                                                  │
│    意图分类（8类）→ 工具选择（6个）→ LLM推理 → TTS回复         │
│                                                              │
│  记忆层：用户画像 + 体征(SQLite) + 皮肤(SQLite) + 对话历史      │
│  知识层：RAG (Milvus Lite) + OTA 热更新                       │
└──────────────────────────────────────────────────────────────┘
        │                                          ▲
        ▼                                          │
┌──────────────────────────────────────────────────────────────┐
│  工具层（ROS2 pub/sub 调度）                                   │
│                                                              │
│  image_capture_node  ← CSI 摄像头拍照                         │
│  vision_bridge_node  ← 多模态皮肤视觉分析                      │
│  vital_daemon        ← 体征数据 SQLite 存储                    │
│  long_term_memory    ← JSONL 对话 + 画像 + 用药管理            │
└──────────────────────────────────────────────────────────────┘

OTA 子系统:
  腾讯云 OTA Server ← HTTP/JWT → OTAClientNode → RAGManagerNode
                                                    │
                                          symlink 原子切换
                                          rag_active ⇄ rag_staging
```

---

## 四、已完成功能清单

### 核心对话
- ASR → TTS 语音闭环
- 本地 MedGemma 4B 推理（llama-server @ localhost:9099）
- FP8 KV Cache 显存优化（纯文本用 FP8 省 3x 显存，多模态自动切 FP16）

### Agent 调度系统
- 8 类意图分类（skin / vitals / medication / diet / report / reminder / emergency / chat）
- 6 个工具注册（拍照 / 体征 / 知识检索 / 用药 / 提醒 / 紧急）
- Function-calling（LLM 自主选择工具，失败回退规则匹配）
- Multi-step plan（先查药名 → 查副作用 → 查体征 → 综合推理）
- Reranker（HashEmbeddingEncoder 零成本重排序）
- 多轮对话历史自动注入 + 会话保存/恢复
- 主动定时提醒（60s 扫描到期任务）
- 紧急 bypass（不走 LLM，0 延迟直接触发）

### 健康数据
- 体征多源采集（BLE模拟/CLI/语音解析）→ SQLite 存储
- HealthAnalysisEngine 自动分级评估（血压/血糖/心率等）
- 皮肤拍照分析（语音触发 → CSI 拍照 → 多模态模型 → 历史对比）

### 记忆系统（四层）
| 层 | 存储 | 内容 |
|------|------|------|
| Working | GPU VRAM (KV Cache) | 当前会话上下文 |
| Short-term | SQLite (vital_records + skin_records) | 近期体征、皮肤记录 |
| Long-term | JSON (user_profile + conversations) | 用户画像、对话历史、用药 |
| Knowledge | Milvus Lite (67 chunks) | 医学知识库 + OTA 热更新 |

### RAG 知识库 + OTA 升级
- 50 篇慢性病管理英文医学文档，Milvus Lite 向量检索
- **OTA 热更新**：云端构建索引 → 边缘 6H 轮询 → 下载校验 → 原子切换（<200ms）
- 详见 [OTA_project.md](OTA_project.md)

### 多模态视觉
- 语音触发皮肤拍照 → CSI 摄像头 → MedGemma 多模态分析 → TTS 播报
- 皮肤记录 SQLite 存储 + 历史对比
- 详见 [MULTIMODAL_IMPLEMENTATION.md](MULTIMODAL_IMPLEMENTATION.md)

### 其他
- Qt 前端（实时对话 + 皮肤分析显示）
- 长期记忆管理（自动随访、用药/习惯追踪、周报/月报生成）
- 个性化健康顾问（用户画像 + 体征趋势 + RAG → LLM 上下文注入）

---

## 五、代码文件清单

```
src/med_agent/
├── med_agent/                     # ROS2 节点
│   ├── agent_node.py              # Agent 中央调度（主节点）
│   ├── rag_manager_node.py        # RAG 热切换管理
│   ├── ota_client_node.py         # OTA 轮询下载客户端
│   ├── asr_node.py                # 语音识别
│   ├── tts_node.py                # 语音合成
│   ├── llm_node.py                # LLM 直接对话（旧，被 agent_node 替代）
│   ├── image_capture_node.py      # CSI 摄像头
│   ├── vision_bridge_node.py      # 多模态视觉编排
│   ├── health_analysis_node.py    # 健康数据分析
│   ├── reminder_node.py           # 提醒节点
│   └── qt_ui_node.py              # Qt 前端
├── utils/
│   ├── agent_core.py              # AgentCore：意图/工具/规划/记忆
│   ├── rag/knowledge_base.py      # RAG：文档加载/分块/向量化/检索
│   ├── large_model_interface.py   # LLM/TTS 调用封装
│   ├── long_term_memory.py        # 长期记忆管理
│   ├── personalized_advisor.py    # 个性化健康建议
│   ├── skin_record_store.py       # 皮肤记录 SQLite
│   └── vital_daemon/              # 体征数据采集存储
│       ├── store.py               # SQLite 存储层
│       ├── normalizer.py          # 数据校验
│       └── daemon_node.py         # ROS2 守护节点
├── config/
│   ├── ota_config.yaml            # OTA 客户端配置
│   └── rag_metadata_template.yaml # KB 元数据模板
└── launch/med_agent.launch.py    # ROS2 启动文件
```

---

## 六、启动方式

```bash
cd /home/jetson/Desktop/med-agent_ws

# 一键启动（含 llama-server + ROS2 全部节点）
./scripts/check_and_start.sh --start

# 或手动逐步启动：
source med-agent/bin/activate
./scripts/start_llama_server.sh          # 1. 启动 LLM
colcon build --symlink-install            # 2. 构建
source install/setup.bash
ros2 launch med_agent med_agent.launch.py # 3. 启动节点
```

Agent 模式（替代 llm_node）：
```bash
ros2 run med_agent agent_node --ros-args -p rag_enabled:=true
ros2 run med_agent rag_manager_node
ros2 run med_agent ota_client_node --ros-args -p jwt_token:="<token>"
```

---

## 七、已知问题

1. CSI 摄像头需用系统 OpenCV（含 GStreamer），venv 版不含
2. FP8 KV Cache 不兼容多模态，加载 mmproj 时自动切 FP16
3. 多模态推理 20-30s（Orin Nano 算力限制），vision_bridge 用独立线程避免阻塞 ROS2
4. 系统级包（cv2, PyQt5）需软链到 venv
5. Milvus Lite 版本必须云边一致（pymilvus==2.6.12, milvus-lite==2.5.1）

---

## 八、文档索引

| 文档 | 内容 |
|------|------|
| [AGENT_ARCHITECTURE.md](AGENT_ARCHITECTURE.md) | Agent 机制设计：Planning/Tool/Memory/Execution 四维度详解 |
| [OTA_project.md](OTA_project.md) | RAG 知识库 OTA 升级：云端接口、边缘节点、热切换机制、测试结果 |
| [FP8_KV_CACHE_COMPLETE.md](FP8_KV_CACHE_COMPLETE.md) | FP8 KV Cache 显存优化：CUDA 内核修改、Flash Attention 适配 |
| [MULTIMODAL_IMPLEMENTATION.md](MULTIMODAL_IMPLEMENTATION.md) | 多模态视觉分析实现：CSI 拍照、模型调用、踩坑记录 |
| [SKIN_MONITOR_DESIGN.md](SKIN_MONITOR_DESIGN.md) | 皮肤监测方案设计 |
| [SKIN_MONITOR_IMPLEMENTATION.md](SKIN_MONITOR_IMPLEMENTATION.md) | 皮肤监测实现记录 |
