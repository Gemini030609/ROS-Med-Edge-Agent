# 皮肤状态持续监测与预警 — 视觉模块设计方案

> 基于现有 MedGemma 1.5-4B 多模态模型 + CSI 摄像头 + ROS2，
> 在 Jetson Orin Nano 上实现离线皮肤健康监测系统。

---

## 一、前置验证

### 1.1 硬件

| 组件 | 状态 |
|------|------|
| 摄像头 | Sony IMX219, CSI, `/dev/video0`, 1280×720@60fps |
| 拍照测试 | ✅ OpenCV + GStreamer 通过 |

### 1.2 模型多模态能力

MedGemma 1.5 GGUF 模型标签中明确包含：

```
dermatology           ← 皮肤科
image-text-to-text    ← 多模态（图像+文本 → 文本）
radiology             ← 放射影像
pathology             ← 病理学
ophthalmology         ← 眼科
chest-x-ray           ← 胸部X光
```

架构为 Gemma 3，视觉编码器（SigLIP）内置在 GGUF 中，无需额外 mmproj 文件。
llama-server 通过标准 OpenAI 兼容的多模态 API 接收图像。

---

## 二、架构设计

### 2.1 新增 ROS2 节点

在现有 ASR → LLM → TTS 链路旁，新增一条视觉支路：

```
                      ┌─────────────────────┐
                      │   image_capture_node │  🆕
                      │  - 摄像头管理        │
                      │  - 拍照/连拍         │
                      │  - 清晰度评估        │
                      └──────┬──────────────┘
                             │ /capture_req (触发)
                             │ /capture_result (图像路径)
                             ▼
┌──────────┐         ┌─────────────────────┐
│ ASR Node │────────→│  vision_bridge_node  │  🆕
│ 语音→文本 │        │  - 意图判断          │
└──────────┘         │  - 多模态请求组装    │
                     │  - 历史检索          │
                     │  - 结果解析/存储     │
                     └──┬────────┬─────────┘
                        │        │
              ┌─────────┘        └─────────┐
              ▼                            ▼
    ┌────────────────┐          ┌──────────────────┐
    │  LLM Node /    │          │  memory_manager  │ (已有)
    │  llama-server  │          │  RAG + Milvus    │
    │  多模态推理    │          │  皮肤记录存储    │
    └────────────────┘          └──────────────────┘
              │
              ▼
    ┌────────────────┐
    │   TTS Node     │ (已有)
    │   语音播报     │
    └────────────────┘
```

### 2.2 节点职责

#### `image_capture_node`（🆕）

| 项目 | 说明 |
|------|------|
| 订阅 | `/capture_request`（TriggerMsg：触发拍照） |
| 发布 | `/capture_result`（ImageResult：图像路径 + 元数据） |
| 功能 | 控制 CSI 摄像头，单张/连拍，清晰度评估，TTS 引导 |

#### `vision_bridge_node`（🆕）

| 项目 | 说明 |
|------|------|
| 订阅 | `/asr_result`（用户语音文本）、`/capture_result`（拍照结果） |
| 发布 | `/capture_request`（触发拍照）、`/tts_text_input`（语音反馈）、`/vision_analysis_result`（分析结果） |
| 功能 | 意图识别、多模态 prompt 组装、历史检索、结果解析、存储 |

### 2.3 通信方式

| 通信 | 类型 | Topic/Service |
|------|------|---------------|
| ASR 文本 | Topic | `/asr_result` (String) |
| 触发拍照 | Topic | `/capture_request` (String, JSON) |
| 拍照结果 | Topic | `/capture_result` (String, JSON) |
| 分析结果 | Topic | `/vision_analysis_result` (String, JSON) |
| TTS 播报 | Topic | `/tts_text_input` (String) |
| 历史检索 | Python API | 直接调用 memory_manager |

所有节点间通过 Topic 松耦合通信，不阻塞主语音链路。

---

## 三、核心时序

### 一次完整的"拍照→分析→播报"交互

```
用户: "看一下我胳膊上的红疹"
  │
  ▼
┌─ ASR Node ──────────────────────────────────────────────────────┐
│ 识别文本: "看一下我胳膊上的红疹"                                  │
│ 发布 /asr_result                                                │
└──────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─ vision_bridge_node ────────────────────────────────────────────┐
│ 1. 意图检测: 关键词包含 "看一下 / 红疹 / 皮肤 / 拍照"           │
│                                                                  │
│ 2. 发布 /capture_request:                                       │
│    {"action": "capture", "body_part": "左前臂",                 │
│     "user_query": "看一下我胳膊上的红疹", "count": 3}            │
│                                                                  │
│ 3. 同时发布 /tts_text_input:                                    │
│    "好的，请把手臂靠近摄像头，保持稳定，正在拍照..."              │
└──────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─ image_capture_node ────────────────────────────────────────────┐
│ 1. 收到 /capture_request                                        │
│ 2. 连拍 3 张（间隔 200ms）                                       │
│ 3. Laplacian 清晰度评分，选最高分的一张                          │
│ 4. 保存为 /tmp/skin_capture_{timestamp}.jpg                     │
│ 5. 发布 /capture_result: {path: "...", score: 0.92, ...}       │
└──────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─ vision_bridge_node ────────────────────────────────────────────┐
│ 4. 检索历史                                                      │
│    memory_manager.search(body_part="左前臂", k=3)               │
│    → 返回最近 3 次左前臂记录                                     │
│                                                                  │
│ 5. 构造多模态请求 → llama-server:                                │
│    {                                                             │
│      "model": "medgemma",                                        │
│      "messages": [{                                              │
│        "role": "system", "content": "<System Prompt>"            │
│      }, {                                                        │
│        "role": "user", "content": [                              │
│          {"type": "image_url",                                   │
│           "image_url": {"url": "data:image/jpeg;base64,..."}},   │
│          {"type": "text",                                        │
│           "text": "当前日期: 2026-05-09\n部位: 左前臂\n<history>│
│                     ...历史记录...\n</history>\n用户问题: ..."}  │
│        ]                                                         │
│      }],                                                         │
│      "max_tokens": 512                                           │
│    }                                                             │
│                                                                  │
│ 6. 收到 MedGemma 回复 → 解析                                     │
│                                                                  │
│ 7. 存储记录:                                                     │
│    memory_manager.store_skin_record({                            │
│      "body_part": "左前臂",                                      │
│      "timestamp": "...",                                         │
│      "image_path": "...",                                        │
│      "description": "...",                                       │
│      "risk_flags": ["asymmetry", "irregular_border"],            │
│      "risk_level": "high"                                        │
│    })                                                            │
│                                                                  │
│ 8. 发布 /tts_text_input: 语音播报要点                            │
└──────────────────────────────────────────────────────────────────┘
  │
  ▼
┌─ TTS Node ───────────────────────────────────────────────────────┐
│ "根据观察，您左前臂的红疹面积约2厘米，颜色不均匀，边界不规则。   │
│  与上周相比面积增大了约30%。建议尽快就医检查。"                    │
└──────────────────────────────────────────────────────────────────┘
```

---

## 四、关键代码

### 4.1 image_capture_node 核心逻辑

```python
#!/usr/bin/env python3
"""CSI camera capture node — 拍照、清晰度评估、连拍择优"""

import cv2
import json
import time
import numpy as np
import rclpy
from rclpy.node import Node
from std_msgs.msg import String

class ImageCaptureNode(Node):
    def __init__(self):
        super().__init__('image_capture_node')

        # CSI camera via GStreamer (nvarguscamerasrc for Jetson ISP)
        self.cap = cv2.VideoCapture(
            'nvarguscamerasrc ! video/x-raw(memory:NVMM),'
            'width=1280,height=720,format=NV12 ! '
            'nvvidconv ! video/x-raw,format=BGRx ! '
            'videoconvert ! video/x-raw,format=BGR ! appsink',
            cv2.CAP_GSTREAMER
        )

        self.create_subscription(String, '/capture_request', self.on_capture_req, 10)
        self.result_pub = self.create_publisher(String, '/capture_result', 10)

    def on_capture_req(self, msg):
        req = json.loads(msg.data)
        count = req.get('count', 1)

        frames = []
        for _ in range(count):
            ret, frame = self.cap.read()
            if ret:
                frames.append(frame)
            time.sleep(0.2)

        if not frames:
            return

        # Laplacian 清晰度评估，选最清晰的
        best = max(frames, key=lambda f: cv2.Laplacian(
            cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())

        ts = int(time.time())
        path = f'/tmp/skin_capture_{ts}.jpg'
        cv2.imwrite(path, best, [cv2.IMWRITE_JPEG_QUALITY, 85])

        result = {
            'path': path,
            'timestamp': ts,
            'quality_score': round(cv2.Laplacian(
                cv2.cvtColor(best, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var(), 2),
            'shape': list(best.shape)
        }
        self.result_pub.publish(String(data=json.dumps(result)))
```

### 4.2 多模态请求构造

```python
import base64
import json
import requests

def build_multimodal_request(image_path: str, system_prompt: str,
                              user_query: str, body_part: str,
                              history_records: list) -> dict:
    """构造 llama-server 多模态请求"""

    # 图像 → base64 data URI
    with open(image_path, 'rb') as f:
        img_b64 = base64.b64encode(f.read()).decode()

    # 历史记录 → <history> 标签
    history_text = ""
    if history_records:
        history_text = "<history>\n"
        for i, r in enumerate(history_records):
            history_text += (
                f"[记录{i+1}] 日期: {r['timestamp']}\n"
                f"部位: {r['body_part']}\n"
                f"描述: {r['description']}\n"
                f"风险标记: {', '.join(r.get('risk_flags', []))}\n\n"
            )
        history_text += "</history>\n"

    user_content = [
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}
        },
        {
            "type": "text",
            "text": (
                f"当前日期: 2026-05-09\n"
                f"观察部位: {body_part}\n"
                f"{history_text}"
                f"用户问题: {user_query}\n"
                f"请按照 System Prompt 中的格式进行分析。"
            )
        }
    ]

    return {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content}
        ],
        "max_tokens": 512,
        "temperature": 0.3  # 低温度保证一致性
    }


def call_llama_multimodal(request: dict):
    """调用 llama-server 多模态接口"""
    resp = requests.post(
        "http://localhost:9099/v1/chat/completions",
        json=request,
        timeout=30
    )
    return resp.json()['choices'][0]['message']['content']
```

### 4.3 皮肤记录存储与检索

```python
import sqlite3
import json
from datetime import datetime

class SkinRecordStore:
    """皮肤记录 SQLite 存储 + Milvus 向量索引"""

    def __init__(self, db_path: str, milvus_collection):
        self.db = sqlite3.connect(db_path)
        self.milvus = milvus_collection
        self._init_table()

    def _init_table(self):
        self.db.execute('''
            CREATE TABLE IF NOT EXISTS skin_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                body_part TEXT NOT NULL,
                image_path TEXT,
                description TEXT,
                color_desc TEXT,
                size_desc TEXT,
                shape_desc TEXT,
                risk_flags TEXT,     -- JSON array
                risk_level TEXT,     -- low/medium/high
                embedding_id TEXT,   -- Milvus vector ID
                created_at TEXT DEFAULT (datetime('now','localtime'))
            )
        ''')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_body_time '
                        'ON skin_records(body_part, timestamp)')
        self.db.commit()

    def store(self, record: dict) -> int:
        """存储一条皮肤记录"""
        # 1. 生成文本嵌入（用于语义检索）
        text_for_embedding = (
            f"部位: {record['body_part']}\n"
            f"描述: {record.get('description', '')}\n"
            f"颜色: {record.get('color_desc', '')}\n"
            f"大小: {record.get('size_desc', '')}"
        )
        embedding_id = self._insert_to_milvus(text_for_embedding)

        # 2. SQLite 存储结构化元数据
        cursor = self.db.execute(
            'INSERT INTO skin_records (timestamp, body_part, image_path, '
            'description, color_desc, size_desc, shape_desc, '
            'risk_flags, risk_level, embedding_id) '
            'VALUES (?,?,?,?,?,?,?,?,?,?)',
            (record['timestamp'], record['body_part'],
             record.get('image_path', ''),
             record.get('description', ''),
             record.get('color_desc', ''),
             record.get('size_desc', ''),
             record.get('shape_desc', ''),
             json.dumps(record.get('risk_flags', [])),
             record.get('risk_level', 'low'),
             embedding_id)
        )
        self.db.commit()
        return cursor.lastrowid

    def search(self, body_part: str, days: int = 90, k: int = 3) -> list:
        """按部位 + 时间检索历史记录"""
        from datetime import timedelta
        date_from = (datetime.now() - timedelta(days=days)).isoformat()

        rows = self.db.execute(
            'SELECT * FROM skin_records '
            'WHERE body_part = ? AND timestamp >= ? '
            'ORDER BY timestamp DESC LIMIT ?',
            (body_part, date_from, k)
        ).fetchall()

        return [dict(r) for r in rows]

    def _insert_to_milvus(self, text: str) -> str:
        """用现有 RAG 的 HashEmbeddingEncoder 生成向量并插入 Milvus"""
        # 复用已有的 KnowledgeBase 基础设施
        import hashlib
        emb_id = hashlib.md5(text.encode()).hexdigest()[:16]
        # ... Milvus insert logic ...
        return emb_id
```

### 4.4 vision_bridge_node 核心

```python
class VisionBridgeNode(Node):
    def __init__(self):
        super().__init__('vision_bridge_node')

        # 订阅
        self.create_subscription(String, '/asr_result', self.on_asr, 10)
        self.create_subscription(String, '/capture_result', self.on_capture, 10)

        # 发布
        self.capture_pub = self.create_publisher(String, '/capture_request', 10)
        self.tts_pub = self.create_publisher(String, '/tts_text_input', 10)

        # 存储
        self.store = SkinRecordStore(...)

        # 意图关键词
        self.skin_keywords = [
            '看一下', '拍照', '红疹', '皮肤', '疙瘩', '斑点', '痣',
            '红肿', '瘙痒', '脱皮', '伤口', '疹子', '水泡', '溃烂'
        ]

    def on_asr(self, msg):
        text = msg.data
        if not any(kw in text for kw in self.skin_keywords):
            return  # 非皮肤相关，交给普通 LLM 链路

        # 推断身体部位
        body_part = self._extract_body_part(text)

        # 触发拍照
        req = {'action': 'capture', 'body_part': body_part,
               'user_query': text, 'count': 3}
        self.capture_pub.publish(String(data=json.dumps(req)))
        self.tts_pub.publish(String(
            data=f"好的，请把{body_part}靠近摄像头，保持稳定，正在拍照..."))

    def on_capture(self, msg):
        result = json.loads(msg.data)

        # 1. 检索历史
        body_part = result.get('body_part', '未知')
        history = self.store.search(body_part, days=90, k=3)

        # 2. 构造多模态请求
        request = build_multimodal_request(
            image_path=result['path'],
            system_prompt=SYSTEM_PROMPT,
            user_query=result.get('user_query', '请分析这张皮肤照片'),
            body_part=body_part,
            history_records=history
        )

        # 3. 调用 MedGemma
        response = call_llama_multimodal(request)

        # 4. 解析结果
        parsed = self._parse_skin_response(response)

        # 5. 存储
        self.store.store({
            'timestamp': datetime.now().isoformat(),
            'body_part': body_part,
            'image_path': result['path'],
            'description': parsed['description'],
            'color_desc': parsed.get('color', ''),
            'size_desc': parsed.get('size', ''),
            'shape_desc': parsed.get('shape', ''),
            'risk_flags': parsed.get('risk_flags', []),
            'risk_level': parsed.get('risk_level', 'low')
        })

        # 6. TTS 播报
        tts_text = self._build_tts_text(parsed)
        self.tts_pub.publish(String(data=tts_text))
```

---

## 五、System Prompt 集成

使用你提供的 System Prompt 草案，+ 动态历史注入：

```
┌──────────────────────────────────────────┐
│ System Prompt（固定，你的草案）           │
│ - 核心能力：描述/对比/建议                │
│ - 规则：不诊断、不推荐药物                │
│ - 格式：[• 当前观察] [• 对比] [• 趋势]   │
├──────────────────────────────────────────┤
│ User Message（动态构造）                  │
│ - 当前日期 + 部位                         │
│ - <history> 标签（从 RAG 检索注入）       │
│ - 用户语音问题                            │
│ - 图像（base64 data URI）                 │
└──────────────────────────────────────────┘
```

---

## 六、存储 Schema

### SQLite: `skin_records`

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键 |
| timestamp | TEXT | ISO 格式时间戳 |
| body_part | TEXT | 身体部位（左前臂/面部/背部等） |
| image_path | TEXT | 本地图片路径 |
| description | TEXT | MedGemma 完整描述 |
| color_desc | TEXT | 颜色特征 |
| size_desc | TEXT | 大小特征 |
| shape_desc | TEXT | 形状特征 |
| risk_flags | TEXT | JSON 数组，如 ["asymmetry", "rapid_growth"] |
| risk_level | TEXT | low / medium / high |
| embedding_id | TEXT | Milvus 向量 ID（语义检索用） |

### 图像存储策略

- 原始分辨率 JPEG, quality=85, 约 100-150KB/张
- 30 天后 cron 清理
- 缩略图可选（前端展示用，初期不做）

---

## 七、部署集成步骤

### 7.1 新增文件清单

```
src/med_agent/
├── med_agent/
│   ├── image_capture_node.py    🆕
│   └── vision_bridge_node.py    🆕
├── utils/
│   └── skin_record_store.py     🆕
├── config/
│   └── med_agent_config.yaml    (修改：加 vision 参数)
├── launch/
│   └── med_agent.launch.py      (修改：加新节点)
├── scripts/
│   └── clean_old_images.sh      🆕 (cron 清理脚本)
└── setup.py
```

### 7.2 setup.py 新增 entry_points

```python
'vision_capture = med_agent.image_capture_node:main',
'vision_bridge = med_agent.vision_bridge_node:main',
```

### 7.3 launch 文件修改

```python
vision_capture = ExecuteProcess(
    cmd=[venv_python, os.path.join(script_dir, 'image_capture_node'),
         '--ros-args', '--params-file', params_file],
    output='screen'
)
vision_bridge = ExecuteProcess(
    cmd=[venv_python, os.path.join(script_dir, 'vision_bridge_node'),
         '--ros-args', '--params-file', params_file],
    output='screen'
)
# 加到 LaunchDescription 中
```

### 7.4 config 新增参数

```yaml
vision:
  ros__parameters:
    camera_device: 0              # CSI /dev/video0
    capture_width: 1280
    capture_height: 720
    capture_count: 3              # 连拍张数
    jpeg_quality: 85
    image_retention_days: 30      # 图片保留天数
    skin_record_db: "~/.ros/med_agent_runtime/skin_records.db"
```

---

## 八、风险点与应对

| 风险 | 概率 | 应对措施 |
|------|------|---------|
| **内存不足 (OOM)** | 中 | 图像 load→encode→release 立即释放；模型已量化(2.3GB)；单请求最多 1 张图 |
| **MedGemma 多模态调用失败** | 中 | 重试 3 次；fallback 纯文本描述；日志记录失败请求 |
| **光照不佳导致图像质量低** | 高 | Laplacian 清晰度评分 + TTS 引导调整角度/光照 |
| **MedGemma 响应不稳定** | 中 | temperature=0.3；规则解析兜底提取关键字段 |
| **5 秒延迟不达标** | 中 | 图像预处理并行化；模型已量化；预加载摄像头 |
| **CSI 摄像头被其他进程占用** | 低 | 启动时检查可用性；独占访问 |
| **存储空间不足** | 低 | 30 天自动清理；JPEG 压缩(85%)；文本记录永久保留 |

### 5 秒延迟预算分解

| 步骤 | 预估耗时 |
|------|---------|
| 摄像头抓拍（3 张连拍） | ~600ms |
| 清晰度评估 + 选最优 | ~100ms |
| JPEG 编码 + base64 | ~200ms |
| 历史检索（SQLite + Milvus） | ~200ms |
| llama-server 推理 | ~3000ms |
| 结果解析 + TTS | ~500ms |
| **总计** | **~4600ms** |

---

## 九、后续扩展

1. **定时自动拍照提醒**：每天固定时间 TTS 提醒用户拍照
2. **多部位跟踪**：同时跟踪多个皮肤问题
3. **趋势图表生成**：面积/颜色变化趋势可视化
4. **家属远程查看**：脱敏后的健康报告（需要网络时）
5. **药品/食物拍照识别**：复用摄像头做多模态识别

---

*文档创建日期: 2026-05-09*
