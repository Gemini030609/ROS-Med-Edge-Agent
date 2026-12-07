# 端侧语音交互功能对照与本轮验证

日期：2026-12-05。范围：当前 ROS 语音链路与 Jetson Orin Nano 上的合成输入验证。

## 对照依据

- Home Assistant Voice Preview Edition 官方介绍列出物理麦克风静音开关、LED 环、音量旋钮，并说明其音频前端使用回声消除、稳定噪声抑制和自动增益：<https://www.home-assistant.io/blog/2024/12/19/voice-preview-edition-the-era-of-open-voice/>。
- Seeed Studio reSpeaker Lite Voice Assistant Kit 官方产品页列出双麦克风远场采集、AEC、NS、AGC 和可编程 RGB LED；它是语音助手开发套件，不能据此推断其内置大模型的效果：<https://www.seeedstudio.com/ReSpeaker-Lite-Voice-Assistant-Kit-p-5929.html>。
- Espressif ESP-SR Audio Front-end 官方文档列出 AEC、NS、VAD、AGC、WakeNet：<https://docs.espressif.com/projects/esp-sr/en/latest/esp32s3/audio_front_end/README.html>。

这些是功能对照依据，不代表两款设备的效果数值或临床能力。

| 功能 | 项目现状 | 本轮处理及证据 |
| --- | --- | --- |
| 唤醒、VAD、ASR 持续监听 | C++ ASR 节点已有 | 原有 `jetson_cpp_asr_virtual_source_result.json` |
| 生成和播放期间继续监听、语音打断 | ASR 监听线程与 Agent/TTS 节点并行；唤醒词加指令可打断旧回合 | 原有 `jetson_voice_barge_in_result.json`；使用虚拟麦克风，未覆盖实体扬声器回声 |
| 流式文本、TTS 分句合成与播放 | Agent/TTS/Web 已有 | 原有 `jetson_tts_stream_result_current.json` |
| 噪声抑制 | WebRTC NS 已有 | 原有 `jetson_noise_suppression_result.json`，只覆盖合成平稳噪声 |
| 免唤醒连续追问 | 此前只在唤醒后等候第一句指令 | 本轮加入正常回合结束后的 8 秒追问窗口；ROS 状态事件在 Jetson 测通 |
| 会话状态提示 | 原有 Agent/TTS 页面状态，无 ASR 追问状态 | 本轮增加 `/voice_interaction_state`，Web 显示追问提示；ROS transient local QoS 允许晚启动订阅端取得最新状态 |
| 回声消除、自动增益 | 当前捕获链路仅有 NS，未见 TTS 远端参考接入 AEC 或 AGC | 仍需实体扬声器和麦克风做回声路径、双讲、误唤醒验证；不能据虚拟麦克风结果宣称全双工声学效果 |
| 麦克风静音 | 此前无用户控制入口 | 本轮增加 Web 控制权校验、ROS `/microphone_control` 和 ASR 输入流关闭/重开；Jetson ROS 探针验证 `muted → idle`。这是软件静音，不能替代物理断电开关 |
| 播报音量 | 此前 TTS 直接播放合成 PCM，页面无调节入口 | 新增 0–100% Web 滑块、控制权校验、ROS `/tts_volume_control` 与 `/tts_volume_state`；Jetson 实际 Piper 播放回合在 50% 时测得 PCM RMS 比 0.5000 |
| 硬件静音、LED/音量旋钮 | 当前软件界面不能等价于设备级硬件控制 | 需确定实际外设、GPIO/音频驱动后接入；物理静音应在采集链路断开并显示明确状态 |

## 本轮改动

`asr_node.cpp` 新增参数 `followup_window_sec`（默认 8 秒，可设 0 关闭）。仅本轮正常播放结束或明确无需 TTS 时开启窗口；播放失败和超时不开放。窗口内识别到无唤醒词的语音会直接发到 Agent。状态发布到 `/voice_interaction_state`，包含 `phase`、`wake_required` 和窗口参数。Web UI 订阅并显示状态。

Jetson 编译与 ROS 探针结果见 `test/voice_followup_final_build.log` 和 `test/jetson_voice_followup_ros_result.json`。探针用 `test_command` 绕开麦克风，通过真实 C++ 节点和 ROS topic 驱动一次回合，观察到 `idle → processing → followup → idle`。这验证了状态切换，未验证实际无唤醒词语音的声学识别率，也未验证实体麦克风打断中的回声消除。

随后新增软件静音：Web 控制权持有者可调用 `/api/microphone/mute`，ASR 监听线程收到 ROS 控制后立即结束当前识别并关闭 PortAudio 输入流，恢复时重新打开。识别结果带有代际标识，避免静音前的旧文本在恢复后被发送。Jetson 再次编译，扩展探针记录 `idle → processing → followup → idle → muted → idle`，结果更新于同一 JSON。网页按钮显示的静音状态来自 ASR 确认事件，不以 HTTP 请求成功代替设备已静音。此探针仍未覆盖外接实体麦克风。

另用 PulseAudio 虚拟麦克风输入现有 Piper 合成 WAV，在首轮结束后的追问窗口内识别到无唤醒词文本 `一 好 今天 是 星期三`，并经 `/asr_result` 发布。逐项记录见 `test/jetson_followup_virtual_mic_result.json`；默认音源在探针退出后已恢复。该验证涵盖了实际 Vosk 识别和 C++ 追问分支，仍不代表实体声学回声下的识别效果。

Web 静音入口的登录、控制权、布尔参数校验及授权后的命令下发已在 Jetson 执行 `test/test_web_microphone_control.py`（1/1 通过）。

修复了 TTS 失败事件早于任务完成事件到达时的状态缓存：缓存现在区分 `done` 和 `error`。虚拟麦克风探针在第二轮模拟此事件顺序，最终进入 `idle`，未再次开放追问窗口；最新 `test/jetson_followup_virtual_mic_result.json` 记录 `idle → processing → followup → processing → idle`。

播报音量改进在流式 TTS 每个待播 PCM 块进入 ALSA mmap、PulseAudio 或 PortAudio 前执行幅度缩放，100% 维持原有 PCM，0% 输出静音。网页显示由 TTS 节点确认的音量值，ROS 状态使用 transient local QoS 供晚启动订阅者读取。Jetson 的 `test/jetson_tts_volume_ros_result.json` 记录了真实 Piper/ROS/PulseAudio 完整回合：音量 50%，输入与输出 PCM RMS 比 0.4999995，播放 `done`；这是数字幅度测量，不是扬声器声压级测量。`test/test_tts_volume_control.py` 2/2、`test/test_web_microphone_control.py` 2/2 在 Jetson 通过；页面内嵌脚本语法与原有 DOM 文本测试在主机通过。当前播放中的整块 PCM 不会在滑块变动瞬间重算音量，调整从下一块生效。
