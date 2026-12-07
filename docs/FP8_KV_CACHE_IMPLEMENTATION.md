# FP8 KV Cache 自定义算子实现文档

> 在 llama.cpp 的 GGML CUDA 后端新增 FP8 (E4M3) 数据类型，用作 KV Cache 存储格式，
> 使对话记忆占用减半（FP16 → FP8），在相同显存下支持更长的上下文。

---

## 一、背景

### 为什么要做 FP8 KV Cache

llama.cpp 推理时，显存被两部分占用：

| 部分 | 大小 | 说明 |
|------|------|------|
| 模型权重 | ~2.3 GB | MedGemma 1.5-4B Q4_K_S 量化，已是最优 |
| KV Cache | ~2-3 GB（默认 FP16） | 存对话中每个 token 的 Key/Value 向量 |

模型权重量化（Q4_K_S）和 KV Cache 压缩是两件独立的事：
- **模型权重量化** = 把模型参数从 FP16 压到 4-bit，减少模型存储
- **KV Cache 压缩** = 把对话记忆从 FP16 压到 8-bit 或 4-bit，让更长的对话不爆显存

**FP8 的优势**：精度比 q4_0 高（8-bit vs 4-bit），同时比 FP16 省一半内存。

### E4M3 格式

FP8 E4M3：1 位符号 + 4 位指数 + 3 位尾数，bias=7。

```
位布局: S EEEE MMM
范围:   ±0.015625 ~ ±448.0
精度:   约 2-3 位有效十进制数字
```

---

## 二、改动的文件和内容

共修改 llama.cpp 的 **8 个文件**，新增约 320 行代码。

### 文件 1：`ggml/include/ggml.h`

**改动**：在 GGML 类型枚举中新增 `GGML_TYPE_F8`。

```c
// 改动前
GGML_TYPE_Q1_0    = 41,
GGML_TYPE_COUNT   = 42,

// 改动后
GGML_TYPE_Q1_0    = 41,
GGML_TYPE_F8      = 42,  // 新增：FP8 E4M3 类型
GGML_TYPE_COUNT   = 43,  // 计数 +1
```

**作用**：让 GGML 框架认识 FP8 这个新数据类型。

---

### 文件 2：`ggml/src/ggml.c`

**改动 1**：新增 CPU 端 FP8↔FP32 编解码函数（约 80 行）。

核心算法——**E4M3 → FP32 解码**：

```
输入：1 字节 E4M3 编码
1. 提取 sign(1bit), exp(4bit), mant(3bit)
2. 如果 exp==0 → 次正规数或零
3. 如果 exp==0xF → NaN
4. 正常数：(-1)^s × 2^(exp-7) × (1 + mant/8)
输出：float
```

核心算法——**FP32 → E4M3 编码**：

```
输入：float
1. 处理零、NaN、无穷
2. 提取 FP32 的 sign(1bit), exp(8bit), mant(23bit)
3. 将指数从 FP32 bias(127) 重映射到 E4M3 bias(7)
4. 将 23 位尾数舍入到 3 位（舍入到最近偶数）
5. 溢出/下溢裁剪到有效范围
输出：1 字节 E4M3 编码
```

**改动 2**：在 `type_traits` 表中新增 F8 条目。

```c
[GGML_TYPE_F8] = {
    .type_name      = "f8",
    .blck_size      = 1,   // 非量化类型，块大小为 1
    .type_size      = 1,   // 每元素 1 字节
    .is_quantized   = false,
    .to_float       = dequantize_row_f8,     // F8 → FP32
    .from_float_ref = quantize_row_f8,       // FP32 → F8
},
```

**作用**：提供 CPU 回退路径——当 CUDA 不能处理 F8 操作时，GGML 会调用这些 CPU 函数。

---

### 文件 3：`ggml/src/ggml-cuda/convert.cuh`

**改动 1**：新增 `__host__ __device__` 的 FP8 转换辅助函数（约 50 行）。

- `ggml_cuda_f8_to_f32(uint8_t e4m3) → float`
- `ggml_cuda_f32_to_f8(float x) → uint8_t`

这两个函数做成 host+device 兼容，可以在 CPU 和 GPU 代码中共用。

**改动 2**：在 `ggml_cuda_cast<dst_t, src_t>()` 模板函数中新增 F8 特化。

```c++
// 新增：FP32 → F8（调用 E4M3 编码）
} else if constexpr (is_same_v<dst_t, uint8_t> && is_same_v<src_t, float>) {
    return ggml_cuda_f32_to_f8(x);

// 新增：F8 → FP32（调用 E4M3 解码）
} else if constexpr (is_same_v<dst_t, float> && is_same_v<src_t, uint8_t>) {
    return ggml_cuda_f8_to_f32(x);
```

**作用**：所有通过 `ggml_cuda_cast` 做类型转换的地方（SET_ROWS、CPY 等）自动获得 FP8 支持。这是 GGML CUDA 后端的"类型转换中枢"。

---

### 文件 4：`ggml/src/ggml-cuda/convert.cu`

**改动 1**：新增 4 个 CUDA kernel。

| kernel | 功能 |
|--------|------|
| `convert_f8_to_f32` | F8 → FP32，256 线程/block |
| `convert_f32_to_f8` | FP32 → F8，256 线程/block |
| `convert_f8_to_f16_kernel` | F8 → FP16（先 F8→FP32→FP16） |
| `convert_f8_to_f32_nc_cuda` | 非连续版本的 F8→FP32（KV cache 实际只需连续版） |

**改动 2**：在 CUDA 类型转换派发表中注册 F8。

- `ggml_get_to_fp16_cuda`：不加 F8（FP16 路径暂不支持，走 FP32 中转）
- `ggml_get_to_fp32_nc_cuda`：加 `convert_f8_to_f32_nc_cuda`

**作用**：提供 GPU 上的批量 FP8↔FP32 转换能力。

---

### 文件 5：`ggml/src/ggml-cuda/cpy.cu`

**改动**：在 `ggml_cuda_cpy()` 的类型分派链中新增 4 个分支。

```c
// F8 → FP32（连续拷贝 + 解码）
} else if (src0->type == GGML_TYPE_F8 && src1->type == GGML_TYPE_F32) {
    convert_f8_to_f32_cuda(src0_ddc, (float*)src1_ddc, ne, main_stream);

// FP32 → F8（连续拷贝 + 编码）
} else if (src0->type == GGML_TYPE_F32 && src1->type == GGML_TYPE_F8) {
    convert_f32_to_f8_cuda((const float*)src0_ddc, src1_ddc, ne, main_stream);

// F8 → FP16（连续拷贝 + 解码）
} else if (src0->type == GGML_TYPE_F8 && src1->type == GGML_TYPE_F16) {
    convert_f8_to_f16_cuda(src0_ddc, (half*)src1_ddc, ne, main_stream);

// F8 → F8（同类型，直接 memcpy）
} else if (src0->type == GGML_TYPE_F8 && src1->type == GGML_TYPE_F8) {
    cudaMemcpyAsync(src1_ddc, src0_ddc, ggml_nbytes(src0), ...);
```

**作用**：KV cache 的拷贝操作——从计算缓冲区写到 cache、从 cache 读到计算缓冲区——支持 FP8 类型。

---

### 文件 6：`ggml/src/ggml-cuda/set-rows.cu`

**改动**：在 `set_rows_cuda()` 的类型分派链中新增 F8 分支。

```c
} else if (dst->type == GGML_TYPE_F8) {
    set_rows_cuda(
        src0_d, src1_d, (uint8_t*)dst->data, ...);  // dst 类型为 uint8_t
```

**作用**：KV cache 的 SET_ROWS 操作——将新 token 的 K/V 写入 cache 的指定位置。通过 `ggml_cuda_cast<uint8_t>(float)` 自动调用 E4M3 编码（在 convert.cuh 中已添加特化）。

---

### 文件 7：`ggml/src/ggml-cuda/ggml-cuda.cu`

**改动 1**：`ggml_backend_cuda_device_supports_op()` 中声明 F8 支持。

- **SET_ROWS**：加 `op->type == GGML_TYPE_F8`
- **CPY**：加 `src0_type == GGML_TYPE_F8` 和 `src1_type == GGML_TYPE_F8`

**作用**：让 GGML 的 CUDA 后端调度器知道 F8 类型的 tensor 可以在 GPU 上执行 SET_ROWS 和 CPY 操作，从而把 KV cache 分配到 CUDA 显存而非 CPU 内存。

---

### 文件 8：`common/arg.cpp`

**改动**：在 `kv_cache_types` 列表中加入 `GGML_TYPE_F8`。

```cpp
const std::vector<ggml_type> kv_cache_types = {
    // ... 原有类型 ...
    GGML_TYPE_Q5_1,
    GGML_TYPE_F8,  // 新增
};
```

**作用**：让 `--cache-type-k f8 --cache-type-v f8` 命令行参数被识别。

---

## 三、当前状态

### 已验证通过

| 阶段 | 状态 | 说明 |
|------|------|------|
| 编译 | ✅ | 全部 80 个编译目标通过，无错误 |
| 模型加载 | ✅ | MedGemma 1.5-4B 成功加载到 CUDA |
| KV Cache 分配 | ✅ | 日志确认：`K (f8): 132.50 MiB, V (f8): 132.50 MiB` |
| 显存调度 | ✅ | `sched_reserve` 完成，1537 个图节点，138 个分片 |
| 首次推理 | ❌ | warmup 阶段 segfault |

### 阻塞原因

**Attention 内核不支持 F8 KV cache**。

KV cache 的工作流是：

```
写入 cache:   FP32(attention输出) → F8(编码) → KV Cache
读取 cache:   F8(解码) → FP16/FP32 → Attention 计算(Q*K^T)
```

目前写入路径已打通（SET_ROWS + CPY），但**读取路径不完整**：

1. **Flash Attention**：检测到 F8 KV cache 后自动禁用（不支持的类型），fallback 到标准 attention
2. **标准 Attention**：在 warmup 推理时尝试从 F8 cache 读数据做 Q*K^T，但 attention kernel 不知道如何将 F8 解量化为 FP16，导致 segfault

需要修改的 attention 内核位于：
- `ggml/src/ggml-cuda/fattn*.cu`（Flash Attention 系列）
- `ggml/src/ggml-cuda/mmvq.cu` / `mmvf.cu`（标准 attention，矩阵-向量乘）

这些是 GGML 中最复杂、最性能敏感的代码，改动风险高。

---

## 四、替代方案：q4_0 KV Cache（已可用）

llama.cpp 已原生支持 `q4_0` 作为 KV cache 类型，且 **Flash Attention 完全支持**，无需任何代码改动：

| 方案 | 每元素位数 | 压缩比(vs FP16) | 精度 | Flash Attn | 状态 |
|------|-----------|-----------------|------|-----------|------|
| f16（默认） | 16-bit | 1x | 高 | ✅ | 已用 |
| **f8** | 8-bit | 2x | 中高 | ❌ | 本文档实现中 |
| **q4_0** | 4-bit | 4x | 中 | ✅ | **推荐先用** |
| q8_0 | 8-bit | 2x | 中高 | ✅ | 可用 |

**使用方法（零代码）：**

```bash
llama-server \
  --model /path/to/model.gguf \
  --cache-type-k q4_0 --cache-type-v q4_0 \
  --host 127.0.0.1 --port 9099 --no-webui
```

q4_0 压缩效果比 FP8 更好（4x vs 2x），代价是精度稍低——但对于 KV cache 来说，4-bit 量化精度通常足够。

---

## 五、后续建议

### 短期（立即可用）

1. 用 `--cache-type-k q4_0 --cache-type-v q4_0` 获得 4x KV cache 压缩
2. 更新 `scripts/start_llama_server.sh` 加上这些默认参数

### 中期（如果想继续 FP8）

1. 在 Flash Attention kernel 中添加 F8→FP16 的即时解量化
   - 文件：`ggml/src/ggml-cuda/fattn-common.cuh`、`fattn.cu`
   - 思路：在读取 K/V cache 时，检测 `src->type == GGML_TYPE_F8`，先调用 `ggml_cuda_f8_to_f32()` 转换为 FP16 再参与 attention 计算
   - 预计工作量：200-400 行 kernel 代码

2. 或在标准 attention 路径（`mmvq.cu`）加 F8 解量化支持

### 长期

1. 将 FP8 的改动提交到 llama.cpp 上游（需要完善 attention 支持并通过所有测试）
2. 考虑利用 Orin 的 FP8 硬件加速单元（Ampere SM 8.7 有原生 FP8 指令）

---

## 六、关于"这算不算自定义算子"

**算。** 这次改动本质上是在 GGML 框架里实现了一套完整的自定义数据类型和算子体系：

| 算子/组件 | 说明 |
|----------|------|
| `ggml_cuda_f32_to_f8` | 自定义量化算子：FP32 → E4M3 |
| `ggml_cuda_f8_to_f32` | 自定义解量化算子：E4M3 → FP32 |
| `ggml_cuda_cast<uint8_t, float>` | 类型转换中枢的 FP8 特化 |
| SET_ROWS with F8 | KV cache 写入的自定义路径 |
| CPY with F8 | KV cache 拷贝的自定义路径 |

这些都符合"自定义算子"的定义——在现有框架中插入针对特定硬件（Jetson Orin, SM 8.7）和特定数据类型（FP8 E4M3）的优化计算路径。

相比于之前说的 Tensor Core INT8 MMA（需要改数十个 kernel，极其复杂），FP8 KV Cache 是更实际的切入点——**它改的是 I/O 路径（存储格式），不是计算路径（矩阵乘法）**，复杂度低一个数量级。

---

*文档创建日期：2026-05-07*
*对应 llama.cpp 版本：基于 `llama.cpp-master`（2026年4月版本）*
