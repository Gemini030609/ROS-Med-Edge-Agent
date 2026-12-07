# Jetson 当前源码隔离验证

本记录对应当前工作区源码在 Jetson Orin Nano (`aarch64`) 上的隔离测试。测试脚本将 Python 源码和示例知识库传到 `/tmp/med-agent-current-source-eval`，使用 `ROS_DOMAIN_ID=190`；未覆盖设备 `~/Desktop/med-agent_ws` 的旧版源码或活动 RAG 目录。设备系统时间与主机日期不一致，以下不依据设备时间戳推定实验日期。

## 复现入口

在 Windows 工作区 `med-agent_ws` 下运行，脚本从标准输入读取 SSH 密码，不保存凭据：

```powershell
'<SSH_PASSWORD>' | python test/jetson_readonly_probe.py
'<SSH_PASSWORD>' | python test/jetson_run_image_smoke.py
'<SSH_PASSWORD>' | python test/jetson_run_tts_smoke.py
'<SSH_PASSWORD>' | python test/jetson_stage_agent_smoke.py --fast
'<SSH_PASSWORD>' | python test/jetson_stage_agent_smoke.py --slow
```

`--slow` 在设备 `127.0.0.1:19099` 临时启动 IQ2 `llama-server`，测试退出时终止该进程。运行前确认端口空闲。测试不启用云端路由。

## 已观察结果

| 路径 | 观察值 | 结论边界 |
|---|---|---|
| 部署核对 | 当前设备工作区缺少 `cerebellum.py`、`cascade_router.py`、`medication_safety_guard.py` 和应用 `medical_graph.json` | 现有活动安装不是本地当前完整版本 |
| 图像 ROS 节点 | `/capture_request` 到 `/capture_result` 成功；1280x720 JPEG，像素标准差 50.2、锐度分数 180.2，约 3.53 秒 | 证实 CSI 采集与文件保存，不证实皮肤医学判断 |
| Piper TTS | 22050 Hz、49664 帧、2.25 秒，RMS 6169.38，峰值 32767 | 证实非静音离线合成，不证实扬声器播放或听感 |
| Agent 快环 | 文本输入“提醒我晚上八点吃药”，执行 `reminder_set` 并发布 `/text_response` 与 `/task_done`，约 1.03 秒 | 文本注入测试，不含麦克风 ASR 或播放 |
| Agent RAG 初始化 | 临时同源知识库加载 38 篇文档、104 个片段和同目录图谱；缓存位于临时索引目录 | ROS 节点可加载同源数据，不代表活动库已更新 |
| Agent 慢环 | 文本输入“高血压患者通常有哪些症状？”，端侧 IQ2 模型、本地路由、2 条文档来源、1 个图谱匹配，约 47.69 秒后返回文字 | 单题可运行性测试，不是准确率或性能分布；回答未作临床评审 |

首次慢环测试暴露 SQLite 跨线程异常，图谱证据未进入工作线程。修复连接的线程配置后，同题复测出现 `Graph:1` 且未再出现该异常。资源监测在缺少 `psutil` 时改读 `/proc/meminfo`；设备日志从 `mem_free=0.0MB` 改为实际可用内存约 3.6-6.4 GB。

## 尚需验证

设备现有麦克风路径曾采集到全零音频，因此 ASR 真实语音输入未通过。扬声器播放、图像咨询完整链路、活动 ROS 应用的知识库/图谱部署、云端级联与弱网交接仍未完成端到端验证。说明书中的准确率或级联效果不能由本轮单题测试推出。
