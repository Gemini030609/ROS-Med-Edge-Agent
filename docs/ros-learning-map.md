# ROS 学习地图

本仓库同时是端侧医疗 Agent 和 ROS 2 学习项目。改代码前先读这份地图。新用到的 ROS 机制，要在文末表格补一行：知识点、它解决的问题、代码落点、还缺什么。

ROS 2 的核心是一张图：节点通过话题、服务、动作交换消息，参数和 launch 决定图怎么长出来，执行器决定回调在哪条线程跑，RMW/DDS 决定字节怎么送到另一台机器。

## 现在已经用上的

| 机制 | 在本项目里做什么 | 代码 |
| --- | --- | --- |
| 工作空间与包 | `src/` 下三个包：`med_agent`（ament_python）、`med_agent_cpp`（ament_cmake）、`interfaces`（消息与服务） | `src/*/package.xml` |
| 节点与 `spin` | 每个进程一个 `rclpy.Node` 或 `rclcpp` 节点，`rclpy.spin` 把回调送进默认单线程执行器 | `src/med_agent/med_agent/agent_node.py`，`src/med_agent_cpp/src/nodes/asr_node.cpp` |
| 话题 | 语音、回答、状态、拍照请求都是发布/订阅。多数载荷是 `std_msgs/String` 里的 JSON | `agent_node.py` 里 `/asr_result`、`/text_response`、`/tts_text_input` |
| 自定义消息 | 音频帧、识别结果、TTS 命令、健康分析结果有独立 `.msg`，比字符串更适合学习类型和生成代码 | `src/interfaces/msg/` |
| 服务 | 请求后必须有一个响应。知识库切换、健康解析、健康分析走服务，不走“发出去就不管”的话题 | `rag_manager_node.py` 的 `rag_manager/switch`；`health_analysis_node.py` |
| 自定义服务 | `.srv` 在 `interfaces` 包生成 `med_agent_interfaces.srv` | `src/interfaces/srv/` |
| 参数 | 节点用 `declare_parameter` 声明默认值，launch 用 YAML 覆盖。密钥放环境变量，不写进参数文件 | `agent_node.py` 开头；`src/med_agent/config/med_agent_host_dev.yaml` |
| 定时器 | 提醒、人工审批超时、状态心跳、电源策略都由 `create_timer` 周期触发 | `agent_node.py` 的 `_reminder_timer` 等 |
| QoS | 默认 `10` 表示 Keep Last、深度 10、Volatile。晚加入的界面收不到旧的人工审批、音量和语音状态，所以这些话题用 `TRANSIENT_LOCAL` | `agent_node.py` 的 `/hitl_approval_request`；`web_ui_node.py` 的语音状态与音量 |
| Launch | Python launch 声明参数、把 YAML 交给节点、同时拉起多个节点 | `src/med_agent/launch/med_agent_host.launch.py` |
| 安装空间 | `get_package_share_directory` 读的是 `install/` 里的份额，不是随手写的源码路径。改完消息或 launch 要重新 `colcon build` | `med_agent_host.launch.py` |

宿主机学习入口是 `ros2 launch med_agent med_agent_host.launch.py`：只有 `agent_node` 和 `web_ui_node`，不依赖麦克风和本地大模型。

## 图上的主要话题

```text
麦克风/ASR -- /asr_result --> agent_node -- /text_response --> web_ui_node
                              |          -- /tts_text_input --> tts_node
                              |-- /capture_request --> image_capture_node
web_ui_node -- 人工审批结果 --> agent_node
```

`ros2 topic list`、`ros2 topic echo /text_response`、`ros2 node info /agent_node` 是核对这张图的三个命令。

## 底层对应关系

- **回调怎么跑。** `rclpy.spin(node)` 使用默认的单线程执行器。定时器和订阅共用这一条线程。回调里若长时间阻塞，心跳和打断都会停。多线程执行器、可重入回调组还没接上，这是下一步要学的点。
- **QoS 不匹配就收不到。** 发布端和订阅端的可靠性、持久性必须兼容。本仓库里普通话题用默认深度队列，状态类话题用 `TRANSIENT_LOCAL`，后启动的 Web 界面仍能拿到最后一条。
- **服务和话题的差别。** 话题是多对多、发完即走。服务是一对一、有请求和响应。`KBSwitch` 适合服务：调用方要知道切换是否成功。语音流适合话题。
- **接口包。** `.msg` / `.srv` 由 `rosidl` 生成 Python 与 C++ 类型。改字段后，依赖它的包都要重编，否则运行的是 `install/` 里的旧类型。
- **两种构建类型。** `med_agent` 是 `ament_python`，入口写在 `setup.py`。`med_agent_cpp` 是 `ament_cmake`，目标写在 `CMakeLists.txt`。交叉编译只覆盖 C++ 包，说明见 `CROSS_COMPILE_GUIDE.md`。
- **RMW。** 节点不直接管网卡。底层是 RMW 加上一种 DDS。同一台机器上能互相发现，是因为它们使用同一个 `ROS_DOMAIN_ID`。学习时可以用 `ROS_DOMAIN_ID` 把实验图和正在跑的图隔开。

## 还没用、适合继续加进项目的

按这个顺序学，每一项都要落到一次真实改动上，并回填到记录表。

1. 执行器与回调组：把阻塞的模型调用移出订阅回调，让定时器仍能跑。
2. 动作（Action）：健康分析这种要进度、可取消的长任务，从服务改成动作。
3. 生命周期节点：把 ASR、TTS、本地模型做成 configure / activate / deactivate，对应现有的电源休眠。
4. 组件容器与进程内通信：把 C++ 音频节点放进同一个 container，打开 intra-process。
5. 参数回调：运行中改 `rag_top_k`、音量，不必重启节点。
6. `ros2 bag`：把一次问诊的话题录下来回放，代替反复对着麦克风测。
7. 用自定义消息替换仍在用 JSON 字符串的主路径，先从 `/asr_result` 开始。

## 记录表

| 日期 | 知识点 | 项目里的用法 | 落点 | 尚未做到 |
| --- | --- | --- | --- | --- |
| 2026-12-08 | 话题、服务、参数、定时器、launch、QoS 持久性、接口包、ament_python / ament_cmake | 见上文「现在已经用上的」 | `src/med_agent`、`src/med_agent_cpp`、`src/interfaces` | 执行器、动作、生命周期、组件、bag、参数回调 |
