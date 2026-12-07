# 多模态视觉模块 — 实现全记录

> 在 Med-Agent 离线语音助手上新增 CSI 摄像头 + 多模态大模型推理能力，
> 实现"语音触发拍照 → MedGemma 图像分析 → 历史对比 → TTS 播报"的完整闭环。
> 本文记录从设计到落地遇到的每个问题和解决方案。

---

## 一、做了什么

### 1.1 整体功能

用户对着麦克风说"检测一下我脸部的皮肤"，系统：
1. ASR 识别语音 → vision_bridge 检测到皮肤意图
2. 触发 CSI 摄像头连拍 3 张，Laplacian 清晰度评分自动择优
3. TTS 语音引导用户调整角度（"请把面部靠近摄像头"）
4. 从 SQLite 检索该部位历史皮肤记录
5. 图片 base64 + System Prompt + 历史记录 → llama-server 多模态推理
6. MedGemma 返回结构化分析（当前观察 / 历史对比 / 趋势 / 建议 / 风险标记）
7. 结果存 SQLite + TTS 语音播报

### 1.2 新增文件

| 文件 | 行数 | 功能 |
|------|------|------|
| `med_agent/image_capture_node.py` | ~160 | CSI 摄像头 ROS2 节点 |
| `med_agent/vision_bridge_node.py` | ~330 | 核心编排节点 |
| `utils/skin_record_store.py` | ~170 | 皮肤记录 SQLite 存储 + 检索 |
| `ros_scripts/image_capture_node` | ~5 | launch wrapper |
| `ros_scripts/vision_bridge_node` | ~5 | launch wrapper |

修改了 `setup.py`、`config/med_agent_config.yaml`、`launch/med_agent.launch.py`。

---

## 二、遇到的问题和解决方案

### 问题 1：摄像头在 ROS2 节点里拍出来是空白帧（sharpness=0.0）

**现象**：独立脚本测试摄像头正常（sharpness 120-290），但 ROS2 节点里
`image_capture_node` 每次拍照 sharpness=0.0，保存的 JPEG 是纯黑/纯白。

**排查过程**：
- 用独立 Python 脚本确认摄像头硬件和 GStreamer 管道正常 ✅
- 在节点代码里加日志发现 `cap.read()` 返回了帧但全部空白
- 对比独立脚本和节点代码：独立脚本**打开摄像头后立即读取**，
  节点是在 `__init__` 时打开，**几分钟后才第一次读取**

**根因**：CSI 摄像头通过 nvarguscamerasrc 打开后长时间不读，
ISP（图像信号处理器）的 buffer 状态退化，后续读取全部返回脏帧。

**解决方案**：每次拍照时重新打开摄像头，拍完立即释放。
不用长连接，用短连接。

```python
# 每次 on_capture_request 里：
cap = cv2.VideoCapture(gst_pipeline, cv2.CAP_GSTREAMER)
# ... flush + capture ...
cap.release()
```

---

### 问题 2：pip 安装的 opencv-python 没有 GStreamer 支持

**现象**：摄像头在 ROS2 节点里无法打开（`cap.isOpened() == False`），
但系统 Python 里完全正常。

**排查过程**：
- `cv2.__version__`：venv 里是 4.13.0（pip 安装），系统是 4.5.4（JetPack 自带）
- `cv2.getBuildInformation()`：pip 版没有 GStreamer backend，系统版有 NVIDIA 的完整支持

**根因**：pip 的通用 opencv-python wheel 不带 GStreamer/NVARGUS 支持。
Jetson 的 CSI 摄像头必须通过 NVIDIA 编译的 OpenCV 访问。

**解决方案**：卸载 pip 版 opencv，在 `image_capture_node.py` 顶部
强制从系统路径加载 OpenCV：

```python
import sys
sys.path.insert(0, '/usr/lib/python3/dist-packages')  # 系统 OpenCV 优先
```

---

### 问题 3：FP8 KV Cache 破坏多模态推理

**现象**：llama-server 加载 mmproj 后，全部请求返回空内容（HTTP 200 但 content=""），
无论是纯文本还是多模态。不加 mmproj 就正常。

**排查过程**：
- 不用 FP8 cache 时：mmproj 正常，多模态推理输出质量很好 ✅
- 用 FP8 cache 时：mmproj 加载无报错，但模型完全不输出

**根因**：我们之前实现的 FP8 KV Cache 自定义算子修改了 K/V 的存储路径。
多模态推理时，视觉 encoder 产生的 token 也经过 KV Cache，
FP8→FP16 转换环节跟视觉 token 的格式不兼容。

**解决方案**：在 `start_llama_server.sh` 里区分两种模式：

```bash
if [ -f "$MMPROJ_FILE" ]; then
    # 多模态模式：用默认 FP16 cache（稳定）
    CMD=(... --mmproj "$MMPROJ_FILE" ...)   # 不加 FP8 参数
else
    # 纯文本模式：用 FP8 cache（省显存，上下文 3x）
    CMD=(... --cache-type-k f8 --cache-type-v f8)
fi
```

---

### 问题 4：mmproj 文件下载和兼容性

**现象**：llama-server 返回 HTTP 500 "image input is not supported - you may need mmproj"。

**排查过程**：
- 检查 MedGemma GGUF 标签：包含 `dermatology`、`image-text-to-text`——确认多模态 ✅
- 检查模型目录：只有 `medgemma-1.5-4b-it-Q4_K_S.gguf`（2.3GB），没有 mmproj 文件
- Q4_K_S 量化只包含 LLM 权重，视觉编码器（SigLIP）需要单独下载

**解决方案**：
1. 从 ModelScope 下载 `mmproj-F16.gguf`（812MB）——→ 不兼容，加载后模型哑火
2. 从 ModelScope 下载 `mmproj-BF16.gguf`（812MB）——→ 确认可用
3. `start_llama_server.sh` 里优先使用 BF16 版本：

```bash
MMPROJ_FILE="$(dirname "$LLAMA_MODEL")/mmproj-BF16.gguf"
if [ ! -f "$MMPROJ_FILE" ]; then
    MMPROJ_FILE="$(dirname "$LLAMA_MODEL")/mmproj-F16.gguf"
fi
```

---

### 问题 5：多模态推理耗时 20+ 秒，ROS2 回调被阻塞

**现象**：vision_bridge 日志显示 "Calling llama-server multimodal..."，
但之后完全没有任何输出——没有响应日志、没有错误日志、没有崩溃日志。
20 多秒后，llm_node（在线 DeepSeek）独立回复了"我看不到图片"。

**排查过程**：
- 用独立 Python 脚本发相同的多模态请求 → 21.5 秒后正常返回 ✅
- 检查 vision_bridge 代码：`requests.post(timeout=30)` 应该能等到
- 但 ROS2 节点日志在 "Calling..." 之后彻底静默

**根因**：ROS2 Python 默认使用单线程 executor。`requests.post()` 是同步阻塞调用，
它占用唯一的回调线程 20+ 秒。在此期间：
- 节点无法处理任何其他回调
- 日志可能被缓冲未及时写入
- 如果超时前的日志没 flush，看起来就像"什么都没有发生"

**解决方案**：将 HTTP 请求放到独立线程中执行，不阻塞 ROS2 executor：

```python
def do_llm_call():
    response = self._call_llm(request)
    # ... process response, publish TTS ...

threading.Thread(target=do_llm_call, daemon=True).start()
```

另将 `llm_timeout` 从 30 秒改为 60 秒（实测需要 20-30 秒）。

---

### 问题 6：llm_node 和 vision_bridge 同时回复

**现象**：用户说"检测一下我脸部的皮肤"后，听到**两条** TTS 回复：
- 第一条：llm_node 的"我无法直接查看您的脸部皮肤..."
- 第二条：vision_bridge 的正确皮肤分析

**根因**：两个节点都订阅了 `/asr_result`，同时收到用户语音文本。
llm_node 调用 DeepSeek 在线 API（当时 `llm_mode: "online"`），
返回"我看不到图片"；vision_bridge 等 20 秒后才返回真实分析。

**解决方案**：在 llm_node 里加皮肤意图检测，命中时跳过：

```python
SKIN_KEYWORDS = ['检测.*皮肤', '看一下.*皮肤', '红疹', '皮疹', ...]

def asr_callback(self, msg):
    if _is_skin_intent(msg.data):
        self.get_logger().info('Skin intent — skipping (handled by vision_bridge)')
        return
    # ... normal LLM flow
```

---

### 问题 7：llm_node 在用在线 DeepSeek 而不是本地模型

**现象**：TTS 播报"您好！我无法直接查看您的脸部皮肤..."，
语气和内容很像通用助手而非医疗专用模型。

**根因**：`med_agent_config.yaml` 里 `llm_mode: "online"`，
platform 配的 `deepseek`。普通对话全部走了云端 DeepSeek API，
本地 MedGemma 只有 vision_bridge 在用（直接调 localhost:9099）。

**解决方案**：`llm_mode` 改为 `"offline"`，让 llm_node 也走本地 llama-server：

```yaml
llm_node:
  ros__parameters:
    llm_mode: "offline"   # 改这里
```

---

### 问题 8：ASR 过于敏感，环境杂音触发识别

**现象**：房间里的轻微动静（敲键盘、挪椅子）都能触发 ASR 的语音检测。

**根因**：`VAD_MODE` 设为 1，WebRTC VAD 的灵敏度太高。
VAD mode 0=最敏感, 3=最不敏感。

**解决方案**：`VAD_MODE` 从 1 改成 3。

---

## 三、架构总结

```
用户语音 "检测一下我脸部的皮肤"
         │
    ┌────▼────┐
    │ ASR Node │ → /asr_result
    └─────────┘
         │
    ┌────▼──────────────┐      ┌─────────────────┐
    │ vision_bridge_node│ ───→ │ image_capture    │ CSI 摄像头
    │  皮肤意图检测     │ ←─── │   连拍3张择优     │
    │  历史检索         │      └─────────────────┘
    │  多模态请求组装   │
    │  结果解析/存储    │ ───→ llama-server:9099 (本地 MedGemma + mmproj)
    └──────────────────┘
         │
    ┌────▼────┐
    │ TTS Node │ → 语音播报
    └─────────┘
         │
    ┌────▼────┐
    │ Qt UI   │ → 实时显示对话 + 皮肤分析
    └─────────┘
```

## 四、关键技术参数

| 参数 | 值 | 说明 |
|------|-----|------|
| 摄像头 | Sony IMX219 CSI, 1280×720@60fps | nvarguscamerasrc |
| 拍照策略 | 连拍 3 张，Laplacian 择优 | 清晰度 120-290 |
| 图片大小 | ~70KB JPEG (quality=85) | |
| 多模态推理耗时 | 20-30 秒 | 本地 Orin Nano |
| llm_timeout | 60 秒 | |
| 历史检索 | SQLite, 同部位 90 天内最近 3 条 | |
| System Prompt | 5 段结构：能力/规则/格式/对比/提醒 | |

---

*文档创建日期: 2026-05-12*
