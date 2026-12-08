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

## 一周学习路线

每天 4 到 6 小时。只跑宿主机图：`ros2 launch med_agent med_agent_host.launch.py`。实验前执行 `export ROS_DOMAIN_ID=42`，和正在使用的图隔开。每天结束在文末记录表加一行。

调用栈从下到上是：你的回调 → `rclpy` / `rclcpp` → `rcl` → `rmw` → 具体 DDS（Fast DDS 或 Cyclone DDS）。一周按这条栈往上走，不从 launch 教程开始。

### 第 1 天：发现与域

一个节点在 DDS 里是一个 Domain Participant。`ROS_DOMAIN_ID` 决定它加入哪个域，不同域的参与者互相看不见。节点名、话题名、类型名由 RMW 注册成 DDS 的 topic。发现分两步：先用组播找到参与者（SPDP），再交换各自的 reader/writer（SEDP）。所以 `ros2 node list` 能看见节点，靠的是发现，不是有人维护一张中心表。

对照代码：`agent_node.py` 末尾的 `rclpy.init` 和 `rclpy.spin`。`init` 创建 context 并加载 `RMW_IMPLEMENTATION` 指向的那一个 rmw。

要做的事：

1. `echo $RMW_IMPLEMENTATION`；空则当前发行版默认是 Fast DDS 或 Cyclone，用 `ros2 doctor --report` 确认。
2. 启动宿主机图，执行 `ros2 topic info /text_response -v`。记下发布端和订阅端各自的 Reliability、Durability、History、Depth。
3. 另开一个终端把 `ROS_DOMAIN_ID` 改成 43，再 `ros2 node list`。列表应为空。改回 42 后又出现。这就是域隔离。

当天不要改业务逻辑。

### 第 2 天：类型与序列化

`.msg` 不是运行时解析的文本。`rosidl` 生成 C 结构体、Python 类，以及 typesupport。线上格式是 CDR：按字段顺序、对齐规则写成字节，没有字段名。订阅端靠类型名匹配，名字相同但定义不同会连上然后读出垃圾，或直接不匹配。

本仓库的裂缝：`src/interfaces/msg/AsrResult.msg` 已经是 `text` + `confidence`，但 `asr_node.cpp` 仍把 JSON 塞进 `std_msgs/String` 发到 `/asr_result`。字符串话题丢的是类型检查。

要做的事：

1. `ros2 interface show std_msgs/msg/String` 和 `ros2 interface show med_agent_interfaces/msg/AsrResult`（包名以 `interfaces/package.xml` 生成结果为准）。
2. 写一个 30 行内的 `rclpy` 发布者，发布 `AsrResult`，用 `ros2 topic echo` 看两个字段。不要改 `agent_node` 的订阅。
3. 在 `build/` 里打开生成的 `AsrResult` Python 文件，找到 typesupport，确认运行时用的是生成代码而不是 YAML。

### 第 3 天：执行器与等待集

`spin` 不是“一直循环调回调”。执行器向 `rcl_wait` 注册订阅、定时器、服务和 guard condition，中间件有事件才返回。默认单线程执行器取出一个就绪句柄，跑完它的回调，才取下一个。`agent_node.py` 里四个定时器（60 秒提醒、1 秒审批超时、5 秒状态、15 秒电源）和全部订阅共用这一条线程。回调里一旦卡住，心跳和审批超时一起停。

要做的事：

1. 在 `_publish_status` 开头临时 `time.sleep(3)`，同时 `ros2 topic hz /edge_agent_status`。周期会从约 5 秒变成约 8 秒。测完删掉这行。
2. 把状态定时器放进单独的 `MutuallyExclusiveCallbackGroup`，节点改用 `MultiThreadedExecutor` 再测一次。`hz` 应恢复。模型调用仍留在原来的组，不要让两组同时写 `_history`。
3. 读懂：互斥组保证组内回调不并发；可重入组允许并发，本项目的对话状态不适合它。

### 第 4 天：QoS 兼容规则

历史深度只决定本端队列，不参与匹配。匹配看这几条（发布端是 offered，订阅端是 requested）：

- 可靠性：`BEST_EFFORT` 的发布者只能配 `BEST_EFFORT` 订阅者。`RELIABLE` 的发布者两种订阅者都能配。
- 持久性：`VOLATILE` 的发布者只能配 `VOLATILE` 订阅者。`TRANSIENT_LOCAL` 的发布者两种都能配。后启动的订阅者只有在双方都是 `TRANSIENT_LOCAL` 时才拿得到匹配前的最后若干条。
- Deadline：发布者承诺的周期必须小于等于订阅者要求的周期。
- Liveliness：`AUTOMATIC` 发布者不能满足要求 `MANUAL_BY_TOPIC` 的订阅者。

代码里的 `10` 是 Keep Last、深度 10、Reliable、Volatile。`/hitl_approval_request` 和音量、语音状态用了 `TRANSIENT_LOCAL`，深度 1，所以后打开的网页还能看到最后一条。

要做的事：

1. 用 `ros2 topic info -v` 对比 `/text_response` 和人工审批话题。
2. 先发布一条 `TRANSIENT_LOCAL` 消息，再启动订阅者，确认收得到。把订阅端改成 `VOLATILE` 再试，确认收不到那条旧消息。
3. 把发布端改成 `BEST_EFFORT`、订阅端保持默认 `RELIABLE`，确认 `topic info` 里出现 incompatible。这是“节点在、话题在、数据没有”的最常见原因。

### 第 5 天：服务在 DDS 上的形状

服务不是第三种传输。RMW 为每个服务建两个话题：`.../_service_event` 或旧实现里的 `rq/<名>` 与 `rr/<名>`，用请求里的 sequence / GUID 把响应对回去。客户端在 `spin` 期间等响应。若在单线程执行器的回调里同步调用本节点自己的服务，响应回调永远排不上，形成死锁。

对照 `rag_manager_node.py` 的 `create_service(KBSwitch, "rag_manager/switch")` 和 `ota_client_node.py` 的 `create_client`。健康分析在 `health_analysis_node.py`，它有开始和结束，没有进度，也没有取消。

要做的事：

1. `ros2 service list -t`，`ros2 interface show` 看 `KBSwitch` 的请求字段和响应字段。
2. 用 `ros2 service call` 打一次 switch，同时 `ros2 topic list` 找出这个服务隐含的话题。
3. 只设计、先不替换：把健康分析写成动作需要的三个通道，goal、feedback、result，外加 cancel。记下若用同步 client 会卡死执行器，所以调用必须异步。

### 第 6 天：参数服务与 launch 进程

每个节点自带参数服务：list、get、set、describe。`declare_parameter` 不声明就 set，会失败。launch 里的 YAML 是在节点启动时通过参数服务灌进去的，不是节点自己读文件。`med_agent_host.launch.py` 里的 `LaunchConfiguration('config')` 做的就是这件事。Launch 进程本身通常不是图里的业务节点，它负责拉起、监视和转发信号。杀掉 launch 会把子进程一起收掉。

要做的事：

1. `ros2 param list /agent_node`，对照 `declare_parameter` 那一段，逐项对上 `language`、`rag_top_k`、`llm_mode`。
2. `ros2 param set /agent_node rag_top_k 4`，再 `ros2 param get`。然后在代码里搜 `rag_top_k`：若只在构造时 `get_parameter` 一次，运行中的 set 不会生效。这就是第 7 天之前要补的参数回调。
3. 读 `get_package_share_directory`。改 `src/` 里的 YAML 却没重编时，节点读的仍是 `install/` 里那份。

### 第 7 天：进程边界与录包

同一进程里的发布和订阅可以走 intra-process：消息以 `unique_ptr` 交接，不进 DDS，因此没有发现、没有 CDR、没有 QoS 网络匹配。跨进程必经 RMW。现在 `asr_node` 是独立的 `rclcpp` 进程，`agent_node` 是另一个 Python 进程，`/asr_result` 一定跨进程。把它们放进同一个组件容器才能谈 intra-process，而且 Python 节点进不了 `rclcpp` 容器。

要做的事：

1. `ros2 bag record /text_response /edge_agent_status`，在网页里发一句话，Ctrl-C 停录。`ros2 bag info` 看消息条数和类型。
2. 关掉节点，`ros2 bag play`，用 `topic echo` 确认回放不需要原来的发布者。
3. 写一段笔记放进记录表：哪些链路必须跨进程（Python 大脑和 C++ 语音），哪些将来可以放进同一个 C++ 容器（采集、降噪、Vosk）。不要在这一天做容器迁移。

## 还没用、适合继续加进项目的

一周结束时，第 3、4、6 天的改动可以留在主干里。动作、生命周期、组件容器留到下一周。下面每做一项，都回填记录表。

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
