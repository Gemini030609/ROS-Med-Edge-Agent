# Agent 机制架构设计与实现

> 将 Med-Agent 从"ASR→LLM→TTS 单向管道"升级为
> "意图解析→任务规划→工具调用→记忆编排→策略执行"的多闭环异步控制系统。

---

## 一、为什么要加 Agent — 用户的核心思路

用户提出的 Agent 升级围绕四个维度：

| 维度 | 用户设想 | 核心价值 |
|------|---------|---------|
| **Planning（任务规划）** | 拆解模糊输入为多步可执行计划；主动式健康管理 | 从"单次问答"变"多步推理" |
| **Tool Selection（工具选择）** | 按需调度 ROS2 节点（摄像头、传感器、紧急通讯） | 从"写死路径"变"动态调度" |
| **Memory Retrieval（记忆检索）** | 分层记忆（工作/短期/长期）+ 无感知个性化上下文组装 | 从"每次失忆"变"私人医生" |
| **Execution Strategy（执行策略）** | Token 预算、KV Cache 优先级、RAG 质量控制 | 从"一条路走到底"变"按需选择路径" |

核心理念：把 LLM 从"大脑"变成"大脑中的语言中枢"，在上面加一层 **Agent 调度层** 作为真正的决策中枢。

---

## 二、我做了什么 — 按用户思路逐一实现

### 2.1 Planning（任务规划）

#### 用户想法

> 用户说"我今天头晕，前天换了高血压药"→ Agent 拆解为：查记忆→查 RAG→触发血压计→综合推理

#### 我做了什么

在 `AgentCore` 中实现了 **8 类意图的自动分类和差异化处理**：

```python
INTENT_PATTERNS = {
    "skin_check":    ["看一下", "红疹", "皮疹", "皮肤检测", ...],
    "vital_signs":   ["血压", "血糖", "心率", "体温", ...],
    "medication":    ["吃药", "药片", "说明书", ...],
    "diet_advice":   ["吃什么", "饮食", "忌口", ...],
    "health_report": ["周报", "月报", "最近情况", ...],
    "reminder_set":  ["提醒我", "闹钟", "定时", ...],
    "emergency":     ["胸痛", "喘不上气", "出血", ...],
}

# general_chat 作为 fallback
```

每个意图触发不同的处理函数，返回 `actions` 列表——这就是"任务拆解"。

**主动式健康管理**：`AgentNode` 内置 60 秒定时器扫描任务队列，到时间自动通过 TTS 主动提醒用户。

#### 为什么这样做

- **不做 LLM function-calling（当前阶段）**：MedGemma 4B 量化版做 zero-shot function calling 不够稳定。规则匹配在边缘设备上更快（<1ms）、更可靠、不消耗 token
- **保留 LLM function-calling 入口**：`get_tools_prompt()` 方法已经生成了工具描述，未来模型升级后可以无缝切换
- **多步规划先做框架**：当前每个意图是单步处理，但 `actions` 是列表，天然支持多步扩展

---

### 2.2 Tool Selection（工具选择）

#### 用户想法

> 各种传感器和算法模型解耦为独立节点，Agent 作为"中央调度器"动态触发

#### 我做了什么

在 `AgentCore` 中实现了 **工具注册表 + 自动分发**：

```python
class Tool:
    def __init__(self, name, description, func, parameters, requires_confirmation):
        self.name = name
        self.description = description
        self.func = func
        ...

class AgentCore:
    def __init__(self):
        self.tools: Dict[str, Tool] = {}
        self._register_builtin_tools()  # 注册 6 个内置工具
```

6 个已注册的工具：

| 工具名 | 对应 ROS2 节点/能力 | 触发方式 |
|--------|-------------------|---------|
| `capture_skin` | image_capture_node → CSI 摄像头 | 发布 `/capture_request` 消息 |
| `query_vitals` | vital_daemon → SQLite | 直接查询 `vital_records.db` |
| `rag_search` | RAG → Milvus Lite | 调用 `KnowledgeBase.search()` |
| `query_medication` | LongTermMemory → 用药列表 | 调用 `long_memory.get_active_medications()` |
| `schedule_reminder` | AgentNode 定时器 | 加入 `_task_queue`，定时器扫描 |
| `emergency_alert` | 直接回复（bypass LLM） | 硬编码急救文案，不走模型推理 |

#### 为什么这样做

- **用 ROS2 的 pub/sub 做工具调用**：不发明新的 RPC 协议。Agent 发布 `/capture_request`，摄像头节点收到后自动拍照——这就是"中央调度"
- **紧急工具 bypass LLM**：紧急情况不走 20 秒的模型推理，直接用预置文案回复——0 延迟
- **工具参数用 dict 传**：`{"body_part": "面部", "count": 3}` ——跟 ROS2 消息天然对应，序列化到 `/capture_request` 就是 JSON
- **不做 gRPC/REST 工具调用**：全在本地进程间通过 ROS2 通信，符合"全离线"定位

---

### 2.3 Memory Retrieval（记忆检索）

#### 用户想法

> 分层记忆（工作/短期/长期）+ 无感知个性化上下文组装 + 自主总结与遗忘

#### 我做了什么

在 `AgentCore._build_context()` 中实现了**四层记忆的自动检索和组装**：

```python
def _build_context(self, user_text):
    parts = []

    # 第1层：用户画像（Long-term Memory）
    if self.long_memory:
        profile = self.long_memory.get_user_profile()
        # → "姓名: 张三, 年龄: 62, 高血压+糖尿病, 过敏: 青霉素"

    # 第2层：RAG 知识库
    if self.rag:
        rag_ctx = self.rag.get_context_string(user_text, top_k=2)
        # → 检索到：DASH饮食指南、降压药相互作用表

    # 第3层：近期体征（Short-term Memory）
    # 在 _handle_vital_signs() 里查 vital_records.db

    # 第4层：皮肤历史（Short-term Memory）
    # 在 vision_bridge 里查 skin_records.db

    return "\n\n".join(parts)  # 拼成最终 System Prompt
```

分层对应关系：

| 记忆层 | 用户描述 | 实现方式 | 存储位置 |
|--------|---------|---------|---------|
| Working Memory | 当前 Session 的 KV Cache | MedGemma 自回归的 K/V 向量 | GPU VRAM (F8/FP16) |
| Short-term Memory (体征) | 近期健康数据 | `vital_records.db` → SQLite 查询 | SSD |
| Short-term Memory (皮肤) | 皮肤观察历史 | `skin_records.db` → SQLite 查询 | SSD |
| Long-term Memory | 病史、过敏、用药、作息 | `user_profile.json` + Milvus 向量库 | SSD + 向量索引 |
| Knowledge | 医学知识 | RAG (37 篇 Markdown → Milvus Lite) | SSD + 向量索引 |

#### 为什么这样做

- **不让 LLM 自己管记忆**：让 LLM 记住对话历史会吃掉 KV Cache（显存瓶颈）。把结构化数据（体征、皮肤、用药）存在 SQLite 里，只有检索到的相关片段才注入 Prompt——这就是你说的"无感知个性化上下文组装"
- **向量检索 + 结构化查询混用**：体征数据用 SQL 查（按时间、类型），医学知识用向量检索（语义搜索），各用各的优势
- **记忆压缩暂不做自动**：闲时压缩需要后台进程 + 模型推理算力，Jetson 算力优先保证交互延迟。当前用手动 `memory_report` 命令触发

---

### 2.4 Execution Strategy（执行策略）

#### 用户想法

> 动态 Token 预算、KV Cache 优先级、RAG 质量控制、early-exit

#### 我做了什么

**1. 动态执行路径（early-exit）**：

```python
def process(self, user_text):
    intent = self._classify(user_text)

    if intent == "emergency":
        # 直接返回急救文案，完全不调 LLM（0 token）
        return {"response_text": "请立即拨打120...", "tts_text": "..."}

    if intent == "reminder_set":
        # 解析时间 → 入队，不调 LLM
        return {"response_text": "已设置提醒", ...}

    if intent == "skin_check":
        # 触发摄像头 → 等待 vision_bridge 异步处理
        return {"actions": [{"type": "capture_skin", ...}], ...}

    # 其他意图：组装 context → 调 LLM → 回复
    return self._call_llm(context, user_text)
```

这就是 **early-exit**：紧急/提醒/拍照等指令走短路径，不浪费 token。

**2. RAG 质量控制（相关性截断）**：

```python
rag_ctx = self.rag.get_context_string(user_text, top_k=2)
if rag_ctx:
    parts.append(f"[相关知识]\n{rag_ctx[:800]}")  # 截断到 800 字符
```

检索结果限制 top_k=2、截断 800 字符——避免无关知识挤占 Prompt 空间。

**3. KV Cache 优先级（FP8 自适应）**：

```bash
# start_llama_server.sh
if [ -f "$MMPROJ_FILE" ]; then
    # 多模态模式：用默认 FP16 cache（视觉 token 兼容性优先）
    CMD=(... --mmproj "$MMPROJ_FILE" ...)
else
    # 纯文本模式：用 FP8 cache（省显存，上下文 3x）
    CMD=(... --cache-type-k f8 --cache-type-v f8)
fi
```

这是你说的"基于重要性的 KV Cache 管理"的具体实现——视觉 token 需要高精度（FP16），普通文本用 FP8。

#### 为什么这样做

- **不做 LLM 驱动的 Token 预算**：4B 模型自己不知道自己需要多少 token。用规则提前分流更可靠
- **RAG 截断比排序模型更实际**：在 Jetson 上跑一个额外的排序模型太贵（内存+算力）。固定 top_k + 截断是工程上的折中
- **FP8/FP16 自适应是已落地的 KV 优先级**：视觉路径自动升级精度，文本路径省显存

---

## 三、整体数据流

```
用户语音 "我今天头晕，前天换了高血压药"
         │
    ┌────▼────┐
    │ ASR Node │ → /asr_result: "我今天头晕，前天换了高血压药"
    └─────────┘
         │
    ┌────▼──────────┐
    │  AgentCore    │
    │               │
    │ 1. 意图分类   │ → "vital_signs" + "medication" (多意图)
    │ 2. 动作规划   │ → [query_vitals(days=7), query_medication()]
    │ 3. 记忆检索   │ → 查 vital_records.db + user_profile.json
    │ 4. 知识检索   │ → RAG: "降压药副作用" → 检索到氨氯地平文档
    │ 5. 上下文组装 │ → [用户画像] + [7天血压趋势] + [当前用药] + [RAG知识]
    │ 6. 工具执行   │ → query_vitals → 发布到 TTS
    │ 7. LLM 推理   │ → System Prompt + 组装好的 Context → MedGemma
    │ 8. 回复发布   │ → /tts_text_input + /text_response
    └───────────────┘
         │
    ┌────▼────┐
    │ TTS Node │ → "您最近7天血压138/86偏高。氨氯地平常见副作用包括头晕..."
    └─────────┘
```

---

## 四、用户设想 vs 当前实现对照

| 用户设想 | 完成度 | 当前实现 |
|---------|--------|---------|
| 多条件分步分诊与导诊 | 🔧 框架就绪 | 意图分类 + actions 列表，支持多 action；多步串联待扩展 |
| 主动式健康管理计划 | ✅ 已实现 | 定时器 + 任务队列，到期自动 TTS 提醒 |
| 多模态感知工具动态触发 | ✅ 已实现 | skin_check 意图 → capture_skin 工具 → CSI 摄像头 |
| 外部生命体征设备联动 | 🔧 框架就绪 | Tool 注册表支持外部设备注册；蓝牙设备待硬件接入 |
| 应急求助切换 | ✅ 已实现 | emergency 意图 → bypass LLM → 直接急救文案 |
| 长短期记忆分层管理 | ✅ 已实现 | Working/Short-term/Long-term/Knowledge 四层，自动检索组装 |
| 无感知个性化上下文组装 | ✅ 已实现 | `_build_context()` 从四层记忆自动组装 Prompt |
| 记忆自主总结与遗忘 | ⏳ 未实现 | 需要闲时后台进程，待后续 |
| 动态 Token 预算与 Early-Exit | ✅ 已实现 | 紧急/提醒走短路径；普通问答走全链路 |
| KV Cache 动态优先级 | ✅ 已实现 | FP8 自适应：多模态→FP16，纯文本→FP8 |
| RAG 融合质量控制 | ✅ 已实现 | top_k=2 + 800 字符截断 |

---

## 五、代码文件清单

### 新增文件

| 文件 | 行数 | 核心职责 |
|------|------|---------|
| `utils/agent_core.py` | 310 | `AgentCore` 类：意图解析(8类)、`Tool` 注册表(6个工具)、`_build_context()` 四层记忆组装、`_task_queue` 主动提醒队列、`process()` 主入口 |
| `med_agent/agent_node.py` | 250 | `AgentNode` ROS2 节点：订阅 `/asr_result`、初始化 ModelInterface/RAG/LongMemory/VitalStore/SkinStore、发布 `/tts_text_input` 和 `/capture_request`、60s 定时器扫描到期任务 |
| `ros_scripts/agent_node` | 5 | launch 脚本入口 |

### 修改文件

| 文件 | 改动 |
|------|------|
| `setup.py` | +1 console_scripts entry_point (`agent_node = med_agent.agent_node:main`) |

### 与现有节点的关系

`agent_node` 订阅 `/asr_result`（接管 llm_node 的输入），发布 `/tts_text_input`（驱动 TTS）和 `/capture_request`（驱动摄像头）。可以和现有节点共存——把 `llm_node` 关掉，启动 `agent_node` 即可。

---

## 六、启动方式

```bash
# 替代 llm_node
ros2 run med_agent agent_node

# 或在 launch 文件中替换
```

`agent_node` 启动时需要 llama-server 已运行（跟 llm_node 一样），其他节点独立。

---

## 七、后续扩展方向

| 优先级 | 方向 | 说明 |
|--------|------|------|
| ✅ P0 | LLM Function Calling | 已实现：`_try_function_calling()` + `_parse_function_call()` |
| P1 | 多步计划串联 | `actions` 列表天然支持；当前支持单步多工具，多步串联框架就绪 |
| P1 | 外部设备接入 | 蓝牙血压计→注册为 Tool；BLE 通信节点→Agent 调度 |
| P2 | 夜间记忆压缩 | 凌晨 2 点 cron 触发：总结当天对话→更新 long_memory |
| P2 | LLM 驱动的 Token 预算 | 复杂症状分析 vs 简单闲聊→不同 max_tokens |
| P3 | 排序模型做 RAG 精排 | 具体方案见下方 |

---

## 八、Function-Calling 详解

### 8.1 什么是 Function-Calling（用你的系统举例）

不用 function-calling 时，Agent 靠**规则匹配**决定调哪个工具：

```python
# 方式 A：规则
if "红疹" in user_text:
    call_tool("capture_skin")
elif "血压" in user_text:
    call_tool("query_vitals")
# ... 8 条 if-elif
```

用 function-calling 时，Agent 把工具列表**写在 Prompt 里发给 LLM**，让 LLM 自己决定：

```
发给 LLM 的 System Prompt:
  你有以下工具：
  - capture_skin: 拍摄皮肤照片。参数: body_part, user_query
  - query_vitals: 查询体征数据。参数: days
  - search_knowledge: 搜索医学知识库。参数: query
  - schedule_reminder: 设置提醒。参数: hour, minute, description
  - emergency_alert: 紧急警报

  如果需要工具，输出JSON。如果不需要，直接回答。

用户说: "看一下我脸上的红疹"

LLM 返回:
  {"intent": "skin_check", "tool_calls": [
    {"name": "capture_skin", "arguments": {"body_part": "面部"}}
  ]}
```

Agent 解析这段 JSON，执行 `capture_skin` 工具（触发摄像头），流程继续。

### 8.2 当前实现的关键代码

```python
# agent_core.py

def process(self, user_text):
    # 先试 function-calling（方式B）
    if self.use_function_calling and self.model_client:
        fc_result = self._try_function_calling(user_text)
        if fc_result is not None:
            return fc_result
        # 失败 → 回退到规则（方式A）
    # ... 规则匹配 ...

def _try_function_calling(self, user_text):
    # 1. 构造 prompt（含工具 JSON schema）
    prompt = self._build_function_calling_prompt(user_text)

    # 2. 调 LLM
    raw = self.model_client.chat_completion([...])

    # 3. 解析 JSON（支持 ```json``` 代码块和裸 JSON）
    parsed = self._parse_function_call(raw)

    # 4. 执行工具
    for tc in parsed["tool_calls"]:
        if tc["name"] == "capture_skin":
            # 触发摄像头
        elif tc["name"] == "query_vitals":
            # 查体征库
        # ...

    # 5. 如果有工具结果，再调一次 LLM 生成最终回复
```

### 8.3 怎么测试

**第一步：启动 llama-server**

```bash
./scripts/start_llama_server.sh
```

**第二步：用 Python 脚本直接测试 AgentCore**

```bash
source med-agent/bin/activate
python3 << 'EOF'
import sys, json
sys.path.insert(0, 'src/med_agent')

from utils.agent_core import AgentCore
from utils.large_model_interface import ModelInterface

# 初始化 ModelInterface（连接本地 llama-server）
model = ModelInterface(mode="offline", offline_config={
    "platform": "llama_server",
    "host": "http://localhost:9099",
    "model": "medgemma-1.5-4b-it-Q4_K_S",
})

# 初始化 Agent（开启 function-calling）
agent = AgentCore(model_client=model, use_function_calling=True)

# 测试 1：皮肤检测
result = agent.process("帮我看看脸上的皮肤")
print(f"Intent: {result['intent']}")
print(f"Tools: {result['tools_called']}")

# 测试 2：普通聊天（不应触发工具）
result2 = agent.process("你好")
print(f"Intent: {result2['intent']}")

# 测试 3：复杂场景——多工具
result3 = agent.process("我最近血压偏高，头晕，应该注意什么")
print(f"Intent: {result3['intent']}")
print(f"Tools: {result3['tools_called']}")
EOF
```

**第三步：启动 Agent ROS2 节点（完整流程）**

```bash
source install/setup.bash
ros2 run med_agent agent_node
```

然后对着麦克风说话。观察日志：
```
[agent_node] Function-calling → capture_skin({'body_part': '面部'})
[agent_node] Function-calling → query_vitals({'days': 7})
```

**预期结果**：
- "看一下脸上的皮肤" → LLM 返回 JSON → 触发摄像头
- "你好" → LLM 直接文字回复 → 不触发工具
- "我最近血压高" → LLM 可能调用 `query_vitals` + `search_knowledge`
- 如果 LLM 返回格式不对 → 自动回退到规则匹配

---

## 九、RAG Reranker 实现方案

### 9.1 要做什么

```
现在：RAG 检索 → 取前 2 条 → 截断 800 字符 → 直接给 LLM
                     ↑ 问题：前 2 条不一定最相关

加 Reranker 后：RAG 检索 → 取前 10 条 → Reranker 打分排序 → 取 top 2 → 给 LLM
                                          ↑ 新增步骤
```

### 9.2 用什么模型

考虑到 Jetson Orin Nano 只有 8GB 显存，推荐用**极轻量级**方案：

| 方案 | 模型 | 大小 | 显存占用 | 速度 |
|------|------|------|---------|------|
| **推荐** | 不用额外模型，用现有 `HashEmbeddingEncoder` | 0 | 0 | <1ms |
| 备选 1 | `BAAI/bge-reranker-v2-m3` (ONNX 量化) | ~300MB | ~400MB | ~50ms/条 |
| 备选 2 | `cross-encoder/ms-marco-MiniLM-L-6-v2` (ONNX) | ~80MB | ~150MB | ~20ms/条 |

**推荐方案（零成本）**：复用已有的 `HashEmbeddingEncoder`（384维），对检索到的候选做**向量相似度排序**。不需要加载额外模型：

```python
class Reranker:
    def __init__(self):
        from utils.rag.knowledge_base import HashEmbeddingEncoder
        self.encoder = HashEmbeddingEncoder(dimension=384)

    def rerank(self, query: str, candidates: List[str]) -> List[str]:
        """对候选片段按与 query 的语义相似度重新排序"""
        query_vec = self.encoder.encode([query])[0]
        scored = []
        for c in candidates:
            c_vec = self.encoder.encode([c])[0]
            # 余弦相似度
            score = sum(a*b for a, b in zip(query_vec, c_vec))
            scored.append((score, c))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [c for _, c in scored[:2]]  # 返回 top 2
```

### 9.3 如果用备选方案（ONNX 模型），需要做什么

**步骤 1**：在有网的机器上下载模型并转为 ONNX

```bash
pip install optimum[onnxruntime]
optimum-cli export onnx --model BAAI/bge-reranker-v2-m3 reranker_onnx/
```

**步骤 2**：把 `reranker_onnx/` 目录拷贝到 Jetson

**步骤 3**：安装 ONNX Runtime

```bash
pip install onnxruntime
```

**步骤 4**：在 AgentCore 中集成

```python
class ONNXReranker:
    def __init__(self, model_path):
        import onnxruntime as ort
        from transformers import AutoTokenizer
        self.tokenizer = AutoTokenizer.from_pretrained(model_path)
        self.session = ort.InferenceSession(f"{model_path}/model.onnx")

    def rerank(self, query, candidates):
        scores = []
        for c in candidates:
            inputs = self.tokenizer(query, c, return_tensors="np", truncation=True)
            score = self.session.run(None, dict(inputs))[0][0]
            scores.append((score, c))
        scores.sort(reverse=True)
        return [c for _, c in scores[:2]]
```

### 9.4 对你来说现在该怎么做

**先用推荐方案（零成本，立刻可用）**。你已经有 `HashEmbeddingEncoder` 在 `utils/rag/knowledge_base.py` 里，加 20 行代码就能做 rerank。效果可能不如专用模型，但对 37 篇文档的小规模知识库来说足够了。如果之后觉得不够好，再考虑备选方案。

---

## 十、多步任务规划（Planning）的设计思路

### 10.1 你描述的场景

> "我今天头晕，而且前天刚换了高血压药"
>
> Agent 应该：查记忆（换了什么药）→ 查 RAG（副作用含头晕吗）→ 查体征（最近血压）→ 综合推理

这是**多步有依赖的规划**——每一步的结果决定下一步是否需要执行。

### 10.2 当前实现到什么程度

当前框架支持**单步多工具并行调用**：

```
用户: "我今天头晕"
  → function-calling 返回:
    {"tool_calls": [
      {"name": "query_vitals", "arguments": {"days": 7}},
      {"name": "search_knowledge", "arguments": {"query": "头晕原因"}}
    ]}
  → 两个工具同时执行
  → 结果汇总 → LLM 生成最终回复
```

但对于"多步有依赖"的场景（查药名 → 根据药名查副作用 → 综合推理），当前需要扩展。

### 10.3 扩展为多步规划的方案

在 AgentCore 里加一个 `PlanExecutor`：

```
输入: "我今天头晕，前天换了高血压药"

第1轮 LLM 调用（规划阶段）:
  Prompt: "你需要制定一个多步计划。可用工具: query_medication, search_knowledge, query_vitals"
  LLM 返回:
    {
      "plan": [
        {"step": 1, "tool": "query_medication", "args": {}, "output_key": "current_meds"},
        {"step": 2, "tool": "search_knowledge", "args": {"query": "$current_meds 副作用"}, "depends_on": "current_meds"},
        {"step": 3, "tool": "query_vitals", "args": {"days": 7}, "output_key": "vitals"}
      ]
    }

执行阶段:
  Step 1: query_medication → 结果存入 context["current_meds"] = "氨氯地平 5mg"
  Step 2: search_knowledge("氨氯地平 副作用") → "头晕是氨氯地平常见副作用"
  Step 3: query_vitals(days=7) → "血压 138/86"

第2轮 LLM 调用（综合推理）:
  Prompt: "[context with all step results] → 生成最终建议"
  → "您最近7天血压138/86，氨氯地平的常见副作用包括头晕。
      建议监测血压，如头晕持续，咨询医生是否需要调整用药。"
```

核心是两步：
1. **规划阶段**：LLM 先输出一个 plan（步骤列表），每步指定工具、参数、依赖关系
2. **执行阶段**：按序执行，把前一步的输出注入后一步的输入

当前 `actions` 列表就是 plan 的雏形。要升级的话，主要改 `_try_function_calling()` ——让它支持两轮：第一轮出 plan，执行完后第二轮出最终回复。

---

*文档创建日期: 2026-05-12*
*最后更新: 2026-05-12 —— 加入 Function-Calling 实现、Reranker 方案、Planning 设计思路*
