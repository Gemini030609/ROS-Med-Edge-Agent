# Jetson full 配置与双模型切换验证（2026-12-04）

设备：Jetson Orin Nano，`192.168.0.100`。工作区：`/home/jetson/Desktop/med-agent_ws`。

## 本轮部署

- `vision` / `full` 配置自动使用 llama.cpp 模型路由器；`voice` 维持纯文本模型启动方式。
- 路由预设一次只加载一个模型：Qwen3.5-4B-UD-Q4_K_XL 处理文本，MedGemma 1.5 4B Q4_K_S + mmproj 处理图像。
- VisionBridge 的多模态请求显式指定 `medgemma-vision`，避免被路由器送到文本模型；`full` ROS 子进程获得 `MED_AGENT_PROFILE`。
- 上述代码、配置和测试文件已与设备逐文件校验 SHA-256 一致；`colcon build --symlink-install --packages-select med_agent` 成功。

## 设备结果

| 验证 | 结果 | 原始记录 |
|---|---|---|
| 视觉定向单测 | 10/10 通过 | `test_vision_suitability.py`、`test_vision_followup_gate.py` |
| 全量 Python 回归 | 170 项，169 通过、1 跳过 | [jetson_unittest_router_full_20261204.log](jetson_unittest_router_full_20261204.log) |
| 正式 `full` 文本话轮 | 本地 Qwen 路由、回答、4 个 TTS 片段和播放完成；首个回答 14888.78 ms，播放完成 29033.61 ms | [文本结果](jetson_medgemma_shared_service_text_router_full_20261204_verified_result.json) |
| 同一 `full` 进程的图片话轮 | MedGemma 返回结构化结果并完成 TTS；分析 35627.55 ms，播放完成 60845.59 ms | [图片结果](jetson_medgemma_shared_service_vision_router_full_20261204_verified_result.json) |
| 文本→图片→文本切换 | 三次请求均有回答；耗时 9436.02 / 19261.85 / 10877.65 ms；结束后路由器退出 | [切换结果](jetson_model_router_probe_result.json) |
| CSI 摄像头→视觉桥→双模型路由器 | 实机取得 640×480 桌面设备画面；MedGemma 判为非皮肤图像，`image_usable=false`、风险未评估、未写皮肤记录，任务完成；耗时 25679.63 ms | [结果](jetson_live_vision_router_20261204_result.json)、[采集图像](jetson_live_vision_router_20261204_capture.jpg)、[服务日志](jetson_live_vision_server_router_20261204.log) |
| `full` 路由配置的深度待机与唤醒 | Jetson 停止模型服务并进入深度待机；唤醒后本地 Qwen 完成 ROS 问答，服务结束后关闭；服务日志确认路由器注册了 Qwen 和 MedGemma | [结果](jetson_ros_real_power_wake_router_20261204_result.json) |

另有独立记录：[合成语音联调](jetson_synthetic_voice_turn_result.json)走通 Piper WAV→生产 C++ Vosk→ROS Agent→Piper TTS；[早期 CSI 相机采集](jetson_camera_capture_current.json)取得 1280×720 图像。两项并非本轮重新测量。

本轮正例图片使用公开、非临床人像文件注入 `/capture_result`；另以真实 CSI 摄像头拍摄桌面设备，验证非皮肤图像被拒绝。语音输入是合成文本或文件馈入。深度待机测试使用隔离端口、合成 ROS 文本输入和人工缩短的待机阈值，不代表操作系统休眠或实测耗电。结果证明相关软件链路可运行，不构成临床图像判读准确率、实体麦克风识别率或扬声器声学质量的测量。视觉风险标签不得当作医学结论。设备直连云端、真实断电和长期稳定性也不由本轮结果覆盖。
