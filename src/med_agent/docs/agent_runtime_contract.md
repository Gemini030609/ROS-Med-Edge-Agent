# Med-Agent 运行时契约（借鉴 inexus motion_contract 的分层思路）

本文回答三件事：  
① Web / 语音入口只调「会话门面」，不直接打大脑；  
② **会话态 / 路由态 / 模型态** 各是什么、谁持有；  
③ 控制权租约与端云任务租约如何协作。

实现入口：
- 小脑编排：`utils/cerebellum.py`
- 大脑后端：`utils/cerebrum.py`
- 端云状态：`utils/edge_cloud_state.py`
- Web 控制权：`utils/session_lease.py`
- 装配：`config/orin_runtime.yaml` + `scripts/with_affinity.sh`

---

## 一、三个容易混的概念

| 概念 | 谁持有 | 何时变化 | 含义 |
|------|--------|----------|------|
| **SessionPhase（会话态）** | `agent_node` | ASR 到达 / 快慢环起止 / TTS 结束 | 用户可感知的对话阶段 |
| **RouteState（路由态）** | `Cerebellum` + `DynamicRouter` | 慢环决策、弱网 handoff | local / cloud / handoff |
| **ModelState（模型态）** | `DualCerebrum` | `activate` / `prefer_local` | 当前推理后端 local \| cloud |

要点：会话态不是路由；路由不是「正在用哪个模型」。云端推理时会话态仍是 `thinking`，模型态才是 `cloud`。

### SessionPhase

| 值 | 含义 |
|----|------|
| `idle` | 空闲，可接受新输入 |
| `listening` | 已收到用户话轮（ASR/Web），尚未结案 |
| `thinking` | 小脑慢环 / 大脑推理中 |
| `speaking` | 正在流式/整段 TTS |
| `error` | 本轮失败，短暂后回 idle |

### RouteState（公开字段）

来自 `RouteDecision` / handoff：

| 字段 | 含义 |
|------|------|
| `target` | `local` \| `cloud` |
| `complexity` / `privacy_level` | 决策依据 |
| `force_local` / `require_sanitize` | 弱网与隐私门闩 |
| `handoff_reason` | 中途切换原因（若有） |

### ModelState

| 字段 | 含义 |
|------|------|
| `cerebrum.active` | `local` \| `cloud` |
| 用完云端 | 默认 `prefer_local()`，稳住 Orin 显存 |

---

## 二、控制权：两套 lease，语义对齐

| Lease | 作用域 | 默认 TTL | 抢占规则 |
|-------|--------|----------|----------|
| **Web ControlSession** | 哪个浏览器可发指令/拍照 | ~30s + heartbeat | 过期可抢；在线 holder 拒绝他人写操作 |
| **Edge↔Cloud task lease** | 哪个大脑在跑当前 task | ~12s | 弱网/失败时 edge 抢回 |

Web 无控制权时：只读状态与对话回放，禁止 `/api/send`、`/api/capture`。

---

## 三、数据流（voice profile）

```
[Web|ASR] --(需 ControlSession)--> /asr_result
        │
        ▼
┌───────────────────┐
│  agent_node       │  SessionPhase: listening → thinking|speaking
│  = 应用门面       │
└─────────┬─────────┘
          │
          ▼
┌───────────────────┐     快环结案 → TTS（跳过大脑）
│  Cerebellum       │
│  fast / slow      │──► RouteState + PrivacyBarrier
└─────────┬─────────┘
          │ 慢环
          ▼
┌───────────────────┐
│  DualCerebrum     │  ModelState local|cloud
└───────────────────┘
          │
          ▼
       TTS / Web 状态面板 / telemetry ring
```

端云协同时：`EdgeCloudStateSync` 用 WAL + 向量钟 + task lease + **checkpoint(offset/hash)** + **Saga 补偿** + **partial_log 序重放** + **semantic_checkpoint**；上云只带脱敏增量包。

### Edge↔Cloud State Sync

| 机制 | 说明 |
|------|------|
| **Checkpoint** | `partial_offset` + `partial_hash`（SHA256 前 16 位），handoff/上云/流式每 N token 打 barrier |
| **幂等续写** | `resume_prompt_suffix()` 注入 offset/hash，大脑从 offset 接着写、勿重复 |
| **SagaPhase** | `begin → routed → reasoning → handoff \| compensate → complete \| failed` |
| **compensate_handoff** | 云端失败/弱网时小脑调用，抢 edge lease + checkpoint + 本地续接（非 2PC） |
| **partial_log** | append-only 分片 + 向量序 `(edge, cloud)` 重放；合并优先 `partial_chunks` |
| **semantic_checkpoint** | 规则抽取 intent/泛化实体/工具进度/风险标记，进上云包与 resume |
| **merge_remote_delta** | 优先 seq-replay；否则 causal/LWW；`partial_hash` 不符拒绝 |

公开状态字段：`saga_phase`、`partial_log_len`、`semantic_topic`、`partial_offset`、`partial_hash`、`partial_integrity_ok`。

上云协议：`med_agent_delta_v3`（含 `semantic_checkpoint` + `partial_chunks`）。

---

## 五、L2 深待机（PowerPolicy）

| 项 | 说明 |
|----|------|
| **触发** | `SessionPhase=idle` 且无线程忙，持续 `power_deep_idle_sec`（默认 600s） |
| **动作** | 停 `llama-server`、QoS 关 RAG graph、**cloud-first**、监控轮询变慢 |
| **唤醒** | ASR / Web `/api/send`（先发 `/power_wake`）→ 恢复策略 + 懒启动 llama |
| **状态** | Web `/edge_agent_status` 字段 `power.power_mode`: `active` \| `deep_idle` |

配置：`config/orin_runtime.yaml` → `power:`；ROS 参数 `agent_node.power_*`。

```yaml
power_l2_enabled: true
power_deep_idle_sec: 600      # 调试可改 60
power_stop_llama: true
power_cloud_first: true
```

脚本：`scripts/stop_llama_server.sh` / `scripts/start_llama_server.sh`。

注意：若 `llama-server` 由 **systemd** 托管且 `Restart=always`，需 `systemctl stop med-agent-llama`，否则停进程后会被自动拉起。

---

## 四、Orin 软实时装配

见 `config/orin_runtime.yaml`：

- ASR / TTS 与 llama CPU 线程分核（软隔离，非 PREEMPT_RT）
- `profile: voice|vision|full` 控制节点集合
- 可通过 `cpu_affinity:=false` 或 `MED_AGENT_CPU_AFFINITY=0` 关闭

---

## 六、多设备平台（Device + Scene）

| 概念 | 说明 |
|------|------|
| **DeviceRegistry** | 终端注册：`device_id` / type / scene / capabilities / heartbeat |
| **SceneProfile** | `home` / `clinic_kiosk` / `ward_screen` / `nurse_station` |
| **OutputRouter** | 结构化 `ui_push` 卡片扇出到具备 `display` 的设备 |

大屏打开：`http://<host>:8080/kiosk?scene=clinic_kiosk`  
手机/平板：`http://<host>:8080/?scene=home`  
外部推送：`POST /api/ui/push`（需控制权）

配置：`config/scene_profiles.yaml`  
实现：`utils/device_registry.py`、`utils/scene_profile.py`、`utils/output_router.py`
