# Jetson 端侧健康运行时验证

验证日期：2026-12-02。设备为 Jetson Orin Nano，测试使用 ROS_DOMAIN_ID=190，并将当前源码解压到 `/tmp/med-agent-health-runtime-eval`，没有覆盖设备原始工作区。

## 验证入口

```powershell
$env:MED_AGENT_JETSON_PASSWORD='111111'
python test/jetson_health_runtime_smoke.py
```

结果文件为 `test/jetson_health_runtime_result.json`。

## 实测结果

| ROS 链路 | 输入 | 观察结果 |
|---|---|---|
| `/medication_safety_request` → `/medication_safety_decision` | 布洛芬 800 mg，合并阿司匹林，胃溃疡 | `allowed=false`，3 条高风险规则命中，`audited=true` |
| `/vital_sample` → `/proactive_health_alert` | 24 个 120 mmHg 基线样本后输入 180 mmHg | `critical`，触发 local_voice、family_push、emergency_contact 三级升级 |
| `/health_event_input` → `/health_event_timeline` | voice、vital、image 三模态，带 1000 ms 和 -500 ms 时钟偏移 | 聚合为 1 个事件，时间校正后事件跨度 1500 ms |
| `/cascade_verify_request` → `/cascade_verify_result` | 置信度 0.95，证据支持 400 mg 每日 2 次 | 5 项检查通过，`support_ratio=1.0` |

本次同时修正了时间线的单位处理。运行时 Unix 时间戳按秒处理，`clock_offset_ms` 按毫秒处理，并兼容历史毫秒时间戳基准测试。离线 100 题基准复测通过，时间线关联 F1 为 1.0。

## 证据边界

这组结果证明 ROS 适配和四个确定性模块在 Jetson 上可运行。它不等价于医学问答准确率，也不覆盖真实麦克风 ASR、扬声器播放、图像医学判读或端云弱网切换。
