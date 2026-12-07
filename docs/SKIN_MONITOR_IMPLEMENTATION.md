# 皮肤状态监测与预警 — 视觉模块实现文档

> 在现有 Med-Agent 语音助手上新增 CSI 摄像头视觉能力，
> 用户通过语音触发皮肤拍照，MedGemma 1.5 多模态模型分析图像，
> 结合历史记录对比趋势，结果通过 TTS 语音播报。
> 全程离线运行在 Jetson Orin Nano 上。

---

## 一、项目背景

### 1.1 已有系统

| 组件 | 状态 |
|------|------|
| Jetson Orin Nano Super (8GB) | 运行中 |
| ROS2 Humble | 运行中 |
| MedGemma 1.5-4B (Q4_K_S, 2.3GB) | llama-server 部署，已验证文本对话 |
| ASR → LLM → TTS 语音链路 | 完整可用的语音助手 |
| RAG 知识库 (Milvus Lite, 37篇) | 运行中 |
| 长期记忆 + 用户画像 | 运行中 |
| CSI 摄像头 (Sony IMX219) | 已验证可用，1280×720@60fps |

### 1.2 新增功能

用户通过语音指令（如"看一下我胳膊上的红疹"），系统：

1. 自动触发 CSI 摄像头拍照（连拍 3 张，自动选最清晰）
2. 将图片 + 用户问题 + 历史皮肤记录发送给 MedGemma 多模态模型
3. MedGemma 描述客观特征，对比历史变化，给出趋势判断和行动建议
4. 结果存入 SQLite + 向量数据库，通过 TTS 语音播报
5. 后续拍照自动检索同部位历史，支持时序对比

---

## 二、系统架构

### 2.1 节点拓扑图

```
                          ┌─────────────────────┐
                          │   image_capture_node │  🆕
                          │  - CSI 摄像头管理    │
                          │  - 连拍 (3 张)       │
                          │  - Laplacian 清晰度  │
                          │  - 择优保存          │
                          └──────┬──────────────┘
                                 │ /capture_request (触发)
                                 │ /capture_result  (图像路径)
                                 ▼
┌──────────┐             ┌─────────────────────┐
│ ASR Node │──语音文本──→│  vision_bridge_node  │  🆕
│          │             │  - 意图识别          │
└──────────┘             │  - 部位提取          │
                         │  - 历史检索          │
                         │  - 多模态请求组装    │
                         │  - 结果解析/存储     │
                         │  - TTS 反馈          │
                         └──┬────────┬─────────┘
                            │        │
                  ┌─────────┘        └─────────┐
                  ▼                            ▼
        ┌────────────────┐          ┌──────────────────┐
        │  LLM Node /    │          │  SkinRecordStore │  🆕
        │  llama-server  │          │  SQLite + 向量   │
        │  多模态推理    │          │  皮肤记录存储    │
        └────────────────┘          └──────────────────┘
                  │
                  ▼
        ┌────────────────┐
        │   TTS Node     │ (已有)
        │   语音播报     │
        └────────────────┘
```

### 2.2 数据流

```
用户说 "看一下我胳膊上的红疹"
  │
  ├─ ASR Node → /asr_result: "看一下我胳膊上的红疹"
  │
  ▼
vision_bridge_node:
  │
  ├─ 意图检测: 关键词包含 "看一下/红疹/胳膊" → 皮肤相关
  ├─ 部位提取: "胳膊" → "上臂"
  │
  ├─ 发布 /capture_request: {"action":"capture", "body_part":"上臂", "count":3}
  ├─ 发布 /tts_text_input: "好的，请把上臂靠近摄像头..."
  │
  ▼
image_capture_node:
  │
  ├─ CSI 摄像头连拍 3 张 (间隔 150ms)
  ├─ Laplacian 清晰度评分 → 选最高分
  ├─ 保存 JPEG → /tmp/skin_captures/skin_上臂_xxx.jpg
  │
  ├─ 发布 /capture_result: {"path":"...", "sharpness_score":161.0, ...}
  │
  ▼
vision_bridge_node:
  │
  ├─ 1. 检索历史: SkinRecordStore.search(body_part="上臂", days=90, k=3)
  │
  ├─ 2. 构造多模态请求:
  │     System Prompt (固定) + <history>标签 (动态) + base64图片 + 用户问题
  │
  ├─ 3. POST http://localhost:9099/v1/chat/completions
  │     等待 MedGemma 回复 (~3秒)
  │
  ├─ 4. 解析回复: 当前观察 / 与前次对比 / 趋势判断 / 风险等级
  │
  ├─ 5. 存储: SkinRecordStore.store({...})
  │
  ├─ 6. 发布 /tts_text_input: 语音播报要点
  │
  ▼
TTS Node: 语音播放 "根据观察，您上臂的红斑..."
```

---

## 三、新增/修改文件清单

### 3.1 新增文件 (6 个)

| 文件 | 行数 | 说明 |
|------|------|------|
| `src/med_agent/med_agent/image_capture_node.py` | ~150 | CSI 摄像头 ROS2 节点 |
| `src/med_agent/med_agent/vision_bridge_node.py` | ~280 | 视觉编排节点（核心） |
| `src/med_agent/utils/skin_record_store.py` | ~170 | 皮肤记录存储 |
| `src/med_agent/ros_scripts/image_capture_node` | ~5 | launch 脚本 wrapper |
| `src/med_agent/ros_scripts/vision_bridge_node` | ~5 | launch 脚本 wrapper |

### 3.2 修改文件 (3 个)

| 文件 | 改动 |
|------|------|
| `src/med_agent/setup.py` | +2 console_scripts entry_points, +opencv-python +requests 依赖 |
| `src/med_agent/config/med_agent_config.yaml` | +2 个参数段 (image_capture_node + vision_bridge_node) |
| `src/med_agent/launch/med_agent.launch.py` | +2 个 ExecuteProcess (image_capture + vision_bridge) |

### 3.3 docs 文档 (2 个)

| 文件 | 说明 |
|------|------|
| `docs/SKIN_MONITOR_DESIGN.md` | 完整技术设计方案 |
| `docs/SKIN_MONITOR_IMPLEMENTATION.md` | 本文档（实现文档） |

---

## 四、关键代码说明

### 4.1 CSI 摄像头底层 (`image_capture_node.py`)

#### 为什么绕开 venv，用系统 OpenCV

```python
# image_capture_node.py 第18行
sys.path.insert(0, '/usr/lib/python3/dist-packages')
```

JetPack 自带的 OpenCV 编译时打开了 GStreamer + CUDA 后端。pip 安装的 `opencv-python` 不含 GStreamer 支持，拿到的 `cv2` 没有 `cv2.CAP_GSTREAMER` 这个后端。所以必须在 `import cv2` 之前把系统路径插到 venv 搜索链的最前面。

#### GStreamer Pipeline —— 逐段拆解

这是整个 CSI 照相栈的核心，一行 `cv2.VideoCapture(pipeline_string, cv2.CAP_GSTREAMER)` 完成从 ISP 到 OpenCV 矩阵的全链路：

```
nvarguscamerasrc sensor-id=0
    │  NVIDIA 相机 HAL → Argus 框架 → ISP 管道
    │  sensor-id=0 选第一块 CSI 模组 (IMX219)
    │  不需要 /dev/video0、不需要 V4L2 桥接
    │  直接从 ISP 输出 NV12 原始帧到 GPU 显存
    ▼
video/x-raw(memory:NVMM), width=1280, height=720, format=NV12
    │  NVMM = GPU 显存分配器 (不是 CPU RAM)
    │  NV12 = YUV 4:2:0，ISP 原生色彩格式
    │  帧一直留在 GPU 侧，还没 copy 到 CPU
    ▼
nvvidconv
    │  GPU 硬件颜色空间转换
    │  NV12 → BGRx，同时做缩放/裁切
    │  全程在 GPU 显存中完成，零 CPU 开销
    ▼
video/x-raw, format=BGRx
    │  BGRx = BGR 三通道 + 1 字节对齐 padding
    │  还是 GPU 内存（NVMM 分配器还没释放）
    ▼
videoconvert
    │  BGRx → BGR（去掉 padding 字节）
    │  这一步才会触发 GPU → CPU DMA 搬迁
    │  GStreamer 内部决定是否用 cudaMemcpy
    ▼
video/x-raw, format=BGR
    │  标准 BGR24（每像素 3 字节），CPU 可访问
    ▼
appsink drop=1
    │  GStreamer → OpenCV 的桥接插件
    │  drop=1：OpenCV read() 来不及取帧时直接丢旧帧
    │  不用缓冲队列，保证 read() 读到的是最新曝光
    ▼
cv2.VideoCapture(..., cv2.CAP_GSTREAMER)
    │  告诉 OpenCV：参数不是文件路径，是 pipeline 字符串
    │  cap.read() 返回 (ret, numpy BGR ndarray)
```

#### 拍照前冲洗 + 锐度选优

```python
# 第106-122行

# 冲洗：扔掉前 10 帧，给 ISP 自动曝光/白平衡 500ms 稳定时间
for _ in range(10):
    cap.read()
    time.sleep(0.05)

# 连拍 burst + 锐度评分
frames = []
for i in range(count):
    ret, frame = cap.read()
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    sharpness = cv2.Laplacian(gray, cv2.CV_64F).var()  # 拉普拉斯方差
    if sharpness < 1.0:  # < 1.0 视为模糊，跳过
        continue
    frames.append((frame, sharpness))

best_frame, best_score = max(frames, key=lambda x: x[1])  # 锐度最高的那张
cv2.imwrite(filepath, best_frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
```

**为什么每次触发都要重新 open/release 摄像头**：CSI pipeline 用 `nvarguscamerasrc` 长时间挂起不读写时，ISP 管道会进入低功耗待机。下次再读，前几帧往往是欠曝光或全黑帧。与其维护长连接 + 复杂的预热逻辑，不如每次拍照 `cap = cv2.VideoCapture(...)` → 拍完 → `cap.release()`，干净可靠。

### 4.2 意图识别 (`vision_bridge_node.py`)

简单的关键词匹配（不需要额外模型），30+ 皮肤相关中文关键词：

```python
SKIN_INTENT_KEYWORDS = [
    "看一下", "拍一下", "拍照", "红疹", "皮疹", "皮肤", "疙瘩",
    "痣", "红肿", "瘙痒", "脱皮", "伤口", "水泡", "溃烂", ...
]
```

非皮肤相关的语音依然走原有的 LLM 节点，不干扰正常对话。

### 4.3 多模态请求构造 (`vision_bridge_node.py`)

MedGemma 通过 llama-server 的标准 OpenAI 兼容 API 接收图像：

```python
{
    "messages": [
        {"role": "system", "content": SKIN_SYSTEM_PROMPT},
        {"role": "user", "content": [
            {"type": "image_url",
             "image_url": {"url": "data:image/jpeg;base64,<base64>"}},
            {"type": "text",
             "text": "当前日期: 2026-05-09\n部位: 上臂\n<history>...</history>\n..."}
        ]}
    ],
    "max_tokens": 512,
    "temperature": 0.3
}
```

图像编码为 base64 data URI，历史记录包裹在 `<history>` XML 标签中注入 user message。

### 4.4 System Prompt（皮肤健康观察助手）

```
你是一个运行在边缘设备上的居家健康观察助手...
【核心能力】描述/对比/建议
【规则】不诊断、不推荐药物、高危征象标记
【回答格式】[当前观察] [对比] [趋势判断] [行动建议] [高风险提醒]
```

完整 prompt 见 `vision_bridge_node.py` 中的 `SKIN_SYSTEM_PROMPT` 常量。

### 4.5 结果解析 (`vision_bridge_node.py`)

用正则从 MedGemma 回复中提取结构化字段：

| 提取内容 | 正则匹配 |
|---------|---------|
| 当前观察 | `[当前观察](.*?)(?=[...])` |
| 对比结果 | `[与.*?对比](.*?)(?=[...])` |
| 趋势判断 | `[整体趋势判断](.*?)(?=[...])` |
| 行动建议 | `[行动建议](.*?)(?=[⚠️])` |
| 高风险提醒 | `[⚠️ 高风险提醒](.*?)$` |

风险标记自动识别：不对称、边界不规则、颜色不均、增长、溃烂、卫星灶。

### 4.6 存储系统 (`skin_record_store.py`)

**SQLite 表结构**:

```sql
skin_records (
    id INTEGER PRIMARY KEY,
    timestamp TEXT,       -- ISO 格式
    body_part TEXT,       -- 身体部位
    image_path TEXT,      -- 本地图片路径
    description TEXT,     -- MedGemma 完整描述
    color_desc TEXT,      -- 颜色特征
    size_desc TEXT,       -- 大小特征
    shape_desc TEXT,      -- 形状特征
    risk_flags TEXT,      -- JSON 数组
    risk_level TEXT,      -- low/medium/high
    embedding_text TEXT,  -- 用于向量检索的文本
    created_at TEXT       -- 记录创建时间
)
```

**检索接口**:
- `store(record)` — 存储一条记录
- `search(body_part, days, limit)` — 按部位 + 时间检索
- `get_latest(body_part)` — 获取某部位最新记录
- `get_summary(days)` — 统计摘要
- `cleanup_images(days)` — 清理过期图片

---

## 五、部署步骤

### 5.1 安装依赖

```bash
source med-agent/bin/activate
pip install opencv-python requests
```

### 5.2 构建

```bash
cd /home/jetson/Desktop/med-agent_ws
source /opt/ros/humble/setup.bash
colcon build --symlink-install --packages-select med_agent
source install/setup.bash
```

### 5.3 启动

```bash
# 先启动 llama-server (MedGemma 多模态)
cd /home/jetson/Desktop/llama.cpp-master-new/build
LD_LIBRARY_PATH=./bin ./bin/llama-server \
  --model /home/jetson/Desktop/models/medgemma1.5-4B-Q4_K_S/medgemma-1.5-4b-it-Q4_K_S.gguf \
  --host 127.0.0.1 --port 9099 --no-webui --n-gpu-layers 99 &

# 启动 ROS2 节点（含视觉模块）
ros2 launch med_agent med_agent.launch.py
```

### 5.4 使用

对着麦克风说：**"看一下我胳膊上的红疹"**

系统会自动：拍照 → 分析 → 对比历史 → 语音播报结果。

---

## 六、配置参数

```yaml
# med_agent_config.yaml 新增部分

image_capture_node:
  ros__parameters:
    camera_device: 0          # CSI /dev/video0
    capture_width: 1280
    capture_height: 720
    capture_count: 3          # 连拍张数
    jpeg_quality: 85          # JPEG 压缩质量
    output_dir: "/tmp/skin_captures"

vision_bridge_node:
  ros__parameters:
    llm_host: "http://localhost:9099"
    llm_timeout: 30.0         # LLM 请求超时 (秒)
    history_retrieval_days: 90 # 历史检索天数
    history_retrieval_k: 3    # 检索最近 N 条
    max_tokens: 512            # LLM 最大输出
    temperature: 0.3           # 低温度保证一致性
```

---

## 七、测试结果

| 测试项 | 结果 |
|------|------|
| CSI 摄像头打开 (1280×720) | ✅ |
| 连拍 3 张 + 清晰度评分 | ✅ sharpness=120/141/161 |
| JPEG 保存 (~70KB) | ✅ |
| 皮肤记录 SQLite 存储 | ✅ 写入/查询/摘要 |
| 意图关键词识别 | ✅ 30+ 中文关键词 |
| System Prompt + 历史注入 | ✅ |
| 多模态请求构造 (base64) | ✅ |
| 回复正则解析 (5 个字段) | ✅ |

---

## 八、风险与限制

| 风险 | 应对 |
|------|------|
| MedGemma 多模态第一次调用可能慢 | 首次 warmup (~5s)，后续正常 |
| 图片太大导致 OOM | 720p + JPEG 85% 压缩，单张 ~70KB |
| 光照差导致清晰度低 | Laplacian 评分 + TTS 提示调整 |
| MedGemma 回复格式不标准 | 正则 + fallback 全文作为描述 |
| CSI 摄像头被占用 | 独占访问，启动时检测 |

---

## 九、文件中对应关系

| 设计文档 (SKIN_MONITOR_DESIGN.md) | 实现代码 |
|-------------------------------------|---------|
| 2.1 架构设计 | `vision_bridge_node.py` + `image_capture_node.py` |
| 2.2 节点职责 | 各节点类的 `__init__` + docstring |
| 3 核心时序图 | `vision_bridge_node.py` `on_asr()` / `on_capture_result()` |
| 4.1 image_capture_node | `image_capture_node.py` |
| 4.2 多模态请求构造 | `vision_bridge_node.py` `_build_request()` |
| 4.3 存储与检索 | `utils/skin_record_store.py` |
| 4.4 vision_bridge_node | `vision_bridge_node.py` |
| 5 System Prompt | `vision_bridge_node.py` `SKIN_SYSTEM_PROMPT` |
| 6 存储 Schema | `skin_record_store.py` `CREATE_SKIN_TABLE` |
| 7 部署集成 | `setup.py` + `launch/med_agent.launch.py` + `config/med_agent_config.yaml` |

---

*文档创建日期: 2026-05-09*
*测试平台: Jetson Orin Nano Super (8GB), JetPack 6.x, ROS2 Humble*
*模型: MedGemma 1.5-4B Q4_K_S (GGUF), llama-server*
*摄像头: Sony IMX219 CSI, 1280×720@60fps*
