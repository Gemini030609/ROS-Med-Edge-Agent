# ROS 学习地图

本仓库同时是端侧医疗 Agent 和 ROS 2 学习项目。学习和接下来的重构都以 C++、`rclcpp` 为准，代码落在 `src/med_agent_cpp`。阅读和做练习时看 `.cpp` / `.h`，不要去改 `src/med_agent` 里的 Python 节点。

仓库里仍有一批 Python 节点（对话、网页、检索、健康分析）。那是当前还能跑的现况，不是学习时要模仿的写法。实时通路已经在 C++：采集、降噪、Vosk、打断、相机。本地模型推理也已经是 C++ 进程 `llama-server`，节点只通过 HTTP 调用它，不把 `llama.cpp` 链进节点。

改代码前先读这份地图。新用到的 ROS 机制，要在文末表格补一行：知识点、它解决的问题、代码落点、还缺什么。

ROS 2 的核心是一张图：节点通过话题、服务、动作交换消息，参数和 launch 决定图怎么长出来，执行器决定回调在哪条线程跑，RMW/DDS 决定字节怎么送到另一台机器。

## 现在已经用上的

| 机制 | 在本项目里做什么 | 代码 |
| --- | --- | --- |
| C++ 包 | `med_agent_cpp` 用 `ament_cmake` 构建，节点继承 `rclcpp::Node` | `src/med_agent_cpp/CMakeLists.txt`，`src/nodes/asr_node.cpp` |
| 节点生命周期 | `rclcpp::init` 建立上下文并加载 RMW；`spin_some` 在主循环里抽回调；退出时 `rclcpp::shutdown` | `asr_node.cpp` 的 `main` 与 `run` |
| 话题 | `/asr_result`、`/asr_interrupt`、`/tts_text_input` 用 `create_publisher` / `create_subscription`，载荷仍是 `std_msgs::msg::String` | `AsrCppNode` 构造函数 |
| QoS | 深度 `5` 或 `10` 是 Keep Last、Reliable、Volatile。语音状态用 `rclcpp::QoS(1).reliable().transient_local()`，后启动的界面还能拿到最后一条 | `/voice_interaction_state` |
| 参数 | `declare_parameter` 给出默认值，再用 `get_parameter(...).as_string()` / `as_int()` 读出 | `vosk_model_path`、`sample_rate`、`noise_suppression_enabled` |
| 自定义消息与服务 | `.msg` / `.srv` 由 `rosidl` 生成 C++ 类型。识别结果已有 `AsrResult`，节点尚未使用 | `src/interfaces/msg/`，`src/interfaces/srv/` |
| 接口包 | `interfaces` 被 `med_agent_cpp` 的 `CMakeLists.txt` 用 `find_package` 依赖 | `package.xml` |
| Launch | 启动脚本仍是 Python launch，这是 ROS 2 拉起进程的方式，不是业务逻辑。它负责同时启动多个 C++ 可执行文件并把 YAML 灌进参数 | `src/med_agent/launch/` |
| 安装空间 | 运行用的是 `install/` 里的可执行文件和份额。改了消息、参数文件或 CMake 都要重新 `colcon build` | `med_agent_cpp` |

宿主机如果还没有麦克风，第一天只用 `ros2 topic` 观察图，不必把 `asr_node` 的音频设备跑起来。

## 图上的主要话题

```text
麦克风 -- asr_node (C++) -- /asr_result --> 对话节点 -- /text_response --> 界面
                         -- /asr_interrupt
                         <-- /microphone_control
                         <-- /tts_turn_playback_done
llama-server (C++ 进程，HTTP) <-- 对话节点，不进同一条 ROS 回调
```

`ros2 topic list`、`ros2 topic echo /asr_result`、`ros2 node info /asr_node` 用来核对这张图。

## 底层对应关系

- **回调怎么跑。** `asr_node` 的采集在独立线程里做 `listen_once_interruptible`，主循环只调用 `rclcpp::spin_some` 处理订阅和发布。识别若写进订阅回调，播放结束和麦克风控制都会被堵住。多线程执行器和回调组还没接上。
- **QoS 不匹配就收不到。** 发布端和订阅端的可靠性、持久性必须兼容。普通话题用深度队列，`/voice_interaction_state` 用 `transient_local`。
- **服务和话题的差别。** 话题是多对多、发完即走，语音结果走话题。服务是一对一、有请求和响应。知识库切换、健康分析目前还在 Python 节点里，重构时用 `rclcpp` 的 `create_service` / `create_client` 重写。
- **接口包。** `.msg` / `.srv` 生成 C++ 头文件。改字段后依赖它的包都要重编，否则运行的是 `install/` 里的旧类型。
- **本地推理。** 计算在 `llama-server`。C++ 节点用 HTTP 客户端访问 `127.0.0.1:9099`，不要在节点里 `llama_load_model`。否则同一份 GGUF 会再占一份显存，生成的几秒也会堵住执行器。
- **RMW。** `rclcpp` 不直接管网卡。它调用的是 RMW，RMW 再调用一种 DDS。Humble 默认是 Fast DDS（`rmw_fastrtps_cpp`），这台 WSL 上改用 Cyclone DDS（`rmw_cyclonedds_cpp`），因为 Fast DDS 在虚拟网卡上发现不了另一个进程。两边的 `RMW_IMPLEMENTATION` 必须相同，并且 `ROS_DOMAIN_ID` 相同，发现报文还得从同一张能组播的网卡出去。

## 一周学习路线

每天 4 到 6 小时。练习写在 `src/med_agent_cpp`，用 `colcon build --packages-select med_agent_cpp` 编译。实验前执行 `export ROS_DOMAIN_ID=42`。每天结束在文末记录表加一行。

调用栈从下到上是：你的回调 → `rclcpp` → `rcl` → `rmw` → 具体 DDS（Fast DDS 或 Cyclone DDS）。这一周都停在同一种 RMW 上做实验：`export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp`。WSL 里还要指定网卡，否则发现会卡住：

```bash
unset ROS_LOCALHOST_ONLY
unset FASTRTPS_DEFAULT_PROFILES_FILE
export CYCLONEDDS_URI='<CycloneDDS><Domain><General><Interfaces><NetworkInterface name="enP40426p0s0"/></Interfaces></General></Domain></CycloneDDS>'
```

RMW 在各天里分别负责这些事：第 1 天选实现、选网卡、按域发现对方，并看多节点、多话题和节点退出后图怎么变；第 2 天把 C++ 结构体交给 DDS 编成 CDR 字节，字节变长则每条消息的通信量变大；第 4 天按 QoS 决定两个端点能不能匹配、队列留几条，可靠传输失败时会重传；第 5 天用隐藏话题把服务的请求和响应对上，服务端进程消失时调用方必须超时；第 7 天区分「进了 DDS」和「进程内根本不经过 RMW」。

每天除了主实验，都要做一次对照：同样的节点，只改一个条件，看图是「还在跑但没数据」「节点从列表消失」还是「进程还在、别人看不见」。条件只改一个，否则分不清是域、网卡、RMW、QoS 还是进程挂了。

通信量不要靠感觉。一条话题的用户数据大约是：消息条数 × 单条 CDR 字节数 × 订阅者个数。发现用的组播是另一份固定开销，节点一多，参与者公告就变多，和业务消息不是同一条流。可靠 QoS 在丢包时还有重传。`ros2 topic hz` 看条数，`ros2 topic bw` 看字节。订阅者从 1 个变成 2 个时，发布端要多送一份，`bw` 应大约翻倍。这就是多节点把通信量顶上去的直接原因。

### 第 1 天：RMW、发现与域

新增的是发现和域，不是消息内容。场景是多个进程抢同一个话题、一个进程带多条话题、发布者退出、查询站错域。后几天不再重复这四类。

节点不打开套接字。`rclcpp::init` 按 `RMW_IMPLEMENTATION` 加载一个 RMW 动态库，创建出的节点在 DDS 里是一个 Domain Participant。`ROS_DOMAIN_ID` 决定它加入哪个域。RMW 在 `CYCLONEDDS_URI` 选定的网卡上发组播：先找到参与者（SPDP），再交换各自的 reader/writer（SEDP）。`ros2 node list` 能看见节点，是因为这条命令自己也进了同一个域，不是因为有中心表。

网卡选错时，节点仍在运行，只是发现报文到不了对方。`lo` 不能组播，Cyclone 会一直等。Fast DDS 在这张 WSL 虚拟网卡上即使域号相同也看不到 `/chatter`。所以第一天的实验用 Cyclone，并且固定 `enP40426p0s0`。

对照 `asr_node.cpp` 的 `main`：`rclcpp::init` 加载的就是这个 RMW。WSL 上还没编出 `asr_node` 时，用 `demo_nodes_cpp` 的 `talker` 充当域里的发布者。

要做的事：

1. `echo $RMW_IMPLEMENTATION`，确认是 `rmw_cyclonedds_cpp`。空字符串表示仍是发行版默认的 Fast DDS。
2. 域 `42` 启动 `ros2 run demo_nodes_cpp talker`，另一终端执行 `timeout --signal=KILL 8 ros2 topic info /chatter -v --no-daemon`。记下 Reliability、Durability、History、Depth。示例程序这里是可靠、易失、Keep Last、深度 7。
3. 只把查询终端的 `ROS_DOMAIN_ID` 改成 43 再查。列表应为空。改回 42 后又出现 `/talker`。`talker` 进程不用重启。这是「进程活着，但查询站错了域」。
4. 多节点、一个话题。`talker` 保持运行。再开一个终端，同样的 RMW、域和网卡，运行 `ros2 run demo_nodes_cpp listener`。`ros2 topic info /chatter -v` 里发布者仍是 1，订阅者变成 1。再开第二个 `listener`，订阅者变成 2。然后 `timeout --signal=KILL 8 ros2 topic bw /chatter`。两个订阅者时发布端要各送一份，带宽大约是一个订阅者的两倍。节点数增加本身不产生业务数据，增加的是订阅者份数，外加每个新进程自己的发现公告。
5. 一个节点、多个话题。`listener` 先停掉。域 `42` 再启动 `ros2 run demo_nodes_cpp talker` 不能提供第二个话题。改跑 `ros2 run demo_nodes_cpp add_two_ints_server` 会得到服务而不是第二条业务话题。这一步用 `ros2 topic list` 看同一个 `talker` 进程除了 `/chatter` 还自动带上 `/rosout` 和 `/parameter_events`。这三条话题频率不同：`/chatter` 大约 1 Hz，另外两条几乎不发。通信量主要跟着发得勤、报文大的那条走，不是节点名下的话题个数。
6. 节点坏了。在 `talker` 终端按 `Ctrl+C`。再执行 `ros2 node list` 和 `ros2 topic info /chatter`。`/talker` 应消失，`/chatter` 变成 `Unknown topic`。订阅者进程还在，但它收不到新数据，因为发布者进程没了，不是因为域或网卡又错了。把 `talker` 重新启动，订阅者不用重启，新的 `Hello World` 会再出现。易失 QoS 不会把停机期间的句子补发给后启动的人。

当天不要改识别逻辑。查询都加 `timeout --signal=KILL 8` 和 `--no-daemon`，避免坏掉的守护进程和卡在错误网卡上的发现。对照时一次只改域、订阅者个数或发布者进程这三样中的一样。

### 第 2 天：类型与序列化

新增的是类型和报文长度。场景换成：两个发布者用同一个话题名字、但类型一个是 `String`、一个是 `AsrResult`。名字对上不等于能读。频率不变时，只把字符串加长，带宽上升来自单条 CDR，不来自节点个数。

`.msg` 由 `rosidl` 生成 C++ 结构体和 typesupport。RMW 发布时不传送字段名，而是让 DDS 按 CDR 把结构体排成字节。类型名相同但定义不同，会连上然后读出坏数据。

裂缝在 C++ 节点里：`src/interfaces/msg/AsrResult.msg` 已有 `text` 和 `confidence`，`asr_node.cpp` 仍发布 `std_msgs::msg::String`。

要做的事：

1. `ros2 interface show std_msgs/msg/String` 和 `ros2 interface show med_agent_interfaces/msg/AsrResult`。包名以编过的 `interfaces` 为准。
2. 在 `med_agent_cpp` 里加一个只用于实验的发布者，类型用生成的 `med_agent_interfaces::msg::AsrResult`，填两个字段后发布。用 `ros2 topic echo` 看字段，不要改现有 `/asr_result` 的订阅方。
3. 在 `build/` 或 `install/` 里打开生成的 `asr_result.hpp`，确认节点包含的是生成头文件，不是自己解析 YAML。
4. 同一条实验话题上连续发两条：一条只有几个字符，一条把 `text` 填到几百字节。用 `ros2 topic bw` 看平均字节上升。类型没变、频率没变，通信量上升只因为单条 CDR 变长。

### 第 3 天：执行器与等待集

新增的是一个进程内部的线程。场景换成：图上还有别的节点在正常发布，只有被堵住的那个节点 `topic hz` 下降，节点名仍在。这和第一天的进程退出不同，也和第四天的 QoS 不匹配不同。两个订阅、一个定时器共用一条执行器线程时，慢的那个把另外两个的处理时间都吃掉。

`rclcpp::spin` 把订阅、定时器、服务注册进 `rcl_wait`，有事件才返回。默认单线程执行器一次只跑一个回调。`asr_node` 没有把识别放进这个执行器：采集线程阻塞在 `listen_once_interruptible`，主线程用 `spin_some` 处理 `/microphone_control` 和播放结束。若把 `listen_once` 挪进订阅回调，这些控制话题会等到一句识别结束。

要做的事：

1. 读 `run()` 里 `while (rclcpp::ok())` 的 `spin_some` 和采集线程的分工，在记录里写清哪条线程碰麦克风、哪条线程碰 ROS 图。
2. 临时在 `spin_some` 之后加 `std::this_thread::sleep_for(3s)`，对控制话题发一条消息，确认处理变慢。测完删掉。
3. 读互斥回调组和可重入回调组：组内互斥表示不会并发；可重入允许并发。识别结果队列现在用 `recognized_mutex` 保护，不适合改成可重入组共享读写。
4. 进程还在、图已经哑了。执行器被一个回调堵住时，`ros2 node list` 仍看得到这个节点，因为它的发现公告还在。`ros2 topic hz` 会掉下去。这和进程崩溃不同：崩溃后节点名会从列表消失。

### 第 4 天：QoS 兼容规则

新增的是端点匹配和重传。场景换成：进程都在、域和网卡都对、话题名字也在，但 `hz` 为 0。再换成订阅者暂停几秒：可靠传输的带宽在恢复时冒出一个尖峰，尽力传输没有这道尖峰。深度盖不住的旧消息两种可靠性都补不回。

QoS 是交给 RMW 的匹配条件，不是节点之间另开的一条通道。历史深度只决定本端队列，不参与匹配。匹配看这几条（发布端是 offered，订阅端是 requested）：

- 可靠性：`BEST_EFFORT` 的发布者只能配 `BEST_EFFORT` 订阅者。`RELIABLE` 的发布者两种订阅者都能配。
- 持久性：`VOLATILE` 的发布者只能配 `VOLATILE` 订阅者。`TRANSIENT_LOCAL` 的发布者两种都能配。后启动的订阅者只有在双方都是 `TRANSIENT_LOCAL` 时才拿得到匹配前的最后若干条。
- Deadline：发布者承诺的周期必须小于等于订阅者要求的周期。
- Liveliness：`AUTOMATIC` 发布者不能满足要求 `MANUAL_BY_TOPIC` 的订阅者。

`create_publisher<String>(topic, 5)` 是 Keep Last、深度 5、Reliable、Volatile。`/voice_interaction_state` 是 `QoS(1).reliable().transient_local()`。

要做的事：

1. 用 `ros2 topic info -v` 对比 `/asr_result` 和 `/voice_interaction_state`。
2. 用一个 C++ 实验节点先发布一条 `transient_local` 消息，再启动订阅者，确认收得到。订阅端改成 `volatile` 再试，确认收不到那条旧消息。
3. 发布端改成 `best_effort`、订阅端保持 `reliable`，确认 `topic info` 里出现 incompatible。两边进程都在，话题名字也在，`topic hz` 却是 0。这是第三种故障：匹配失败，不是进程挂了，也不是域不同。
4. 可靠与尽力。匹配成功后把订阅者暂停几秒再恢复。可靠传输会重传，恢复后能看到积压中仍留在深度里的样本；尽力传输不重传，停掉的那几秒就没了。重传是通信量突然变大的一个原因。深度只有 7 时，停太久的可靠发布者也补不回更早的句子。

### 第 5 天：服务在 DDS 上的形状

新增的是请求必须有人应答。场景换成：发布者进程消失时，订阅者只是安静地没有新消息；服务端进程消失时，客户端会停在一次调用上，直到超时。多个客户端同时叫同一个服务端时，响应靠 sequence 对回各自的调用，不能串到别人的请求上。动作再增加一种情况：两边进程都活着，但这一次任务被取消。

服务不是第三种传输。RMW 仍用 DDS 话题，只是为每个服务建一对隐藏话题，用请求里的 sequence 和 GUID 把响应对回去。在单线程执行器的回调里同步调用本节点自己的服务，响应回调排不上，会卡死。

现有的 `KBSwitch`、健康分析服务还在 Python 节点里。这一天用 C++ 写一个实验服务，不替换它们。

要做的事：

1. `ros2 interface show` 看 `KBSwitch` 的请求字段和响应字段，作为 C++ 服务的参照。
2. 在 `med_agent_cpp` 里写一对 `create_service` / `create_client` 的实验节点，服务名不要用 `rag_manager/switch`。`ros2 service list -t` 之后在 `ros2 topic list` 里找出它隐含的话题。
3. 只设计、先不替换：健康分析若改成动作，需要 goal、feedback、result 和 cancel。客户端用异步发送，避免堵住 `spin`。
4. 服务端坏了。客户端发起调用后把服务端进程杀掉。话题发布者挂了，订阅者只是不再收到新消息；服务调用必须在超时后返回失败，否则调用方会一直占着那条等待。动作比服务多一个取消：客户端还在、服务端还在，但这次目标不要了。

### 第 6 天：参数服务与 launch 进程

新增的是一个进程怎么把多个节点拉起来，以及其中一个死掉时谁负责。场景换成：手工开的 `talker` 死了就没了；用 launch 拉起的两个节点，杀掉其中一个，看另一个是否还在，launch 会不会把死掉的那个再拉起来。参数用错文件时进程仍在，行为是错的，节点列表不会为空。

每个节点自带参数服务。`declare_parameter` 不声明就 `set`，会失败。Launch 里的 YAML 在进程启动时灌进参数服务，节点不是自己打开那份文件。Launch 脚本可以继续用 Python 写，它拉起的进程是 C++ 可执行文件。

要做的事：

1. 启动 `asr_node`，`ros2 param list /asr_node`，对照 `declare_parameter` 的 `sample_rate`、`vad_mode`、`noise_suppression_level`。WSL 上还没有这个可执行文件时，用两个 `demo_nodes_cpp` 进程放进一个最小 launch，练习同样的启动和退出。
2. `ros2 param set` 一个已经声明的参数。构造函数里只 `get_parameter` 一次的话，运行中的 set 不会改变已经打开的设备。要生效就得注册 `add_on_set_parameters_callback`。对一个没声明的参数名执行 set，命令失败，节点继续跑。
3. 确认改了 `CMakeLists.txt` 或消息后，不重新 `colcon build`，跑的仍是 `install/` 里的旧二进制。这是「进程是新开的，行为仍是旧的」。
4. 在 launch 里同时拉起两个节点。`node list` 应看到两个名字。只杀掉其中一个进程，另一个还在；被杀掉的名字消失。若 launch 没有配置自动重启，它不会自己回来。这和第一天单进程退出是同一现象，新的是：剩下的节点和它们之间的话题不受影响。

### 第 7 天：进程边界、推理进程与录包

新增的是进程边界和录包回放。场景换成三种互不影响的失败：ROS 发布者退出后，订阅者没有新的识别结果；`llama-server` 退出后，ROS 图里的节点都还在，只是对话请求失败；回放 bag 时原来的发布者已经不在，订阅者仍能收到当时的消息。录两个话题时，bag 的体积大约是两条 `bw` 之和，不是节点个数。

同一进程里的发布和订阅可以走 intra-process：消息以 `unique_ptr` 交接，不进 RMW，也就没有发现、没有 CDR、没有网卡。采集、降噪、Vosk 都在 `asr_node` 这一个进程里，它们之间现在是函数调用，不是话题。一旦识别结果发给另一个进程，就一定经过 RMW 和选定的那张网卡。

`llama-server` 必须留在单独的进程。对话节点将来改成 C++ 之后，仍然用 HTTP 访问它，不要放进组件容器，也不要和 ASR 共用一个进程。

要做的事：

1. `ros2 bag record /asr_result /voice_interaction_state`，制造一条识别或状态变化后停录。`ros2 bag info` 看条数和类型名。
2. 关掉节点，`ros2 bag play`，用 `topic echo` 确认回放不需要原来的发布者。
3. 在记录表写清三条进程边界：音频处理留在 `asr_node`；识别结果跨进程走话题；模型推理留在 `llama-server`。不要在这一天做容器迁移。
4. 回放时把 `ROS_DOMAIN_ID` 改成另一个数。正在域 `42` 里跑的实时订阅者收不到这次回放。录包不是魔法通道，它仍是一个站在某个域里的发布者。

## 还没用、适合继续加进 C++ 的

一周结束时，第 2、4、5 天的实验节点可以留在 `med_agent_cpp`。动作、生命周期、组件容器留到下一周。下面每做一项，都回填记录表。

1. 执行器与回调组：控制话题和定时器继续走执行器，阻塞式识别留在采集线程。
2. 动作：健康分析这种要进度、可取消的长任务，用 `rclcpp_action` 重写。
3. 生命周期节点：把 ASR 和播放做成 configure / activate / deactivate，对应休眠。`llama-server` 仍是外部进程，只在 deactivate 时停掉服务，不把模型载入节点。
4. 组件容器：只考虑把采集、降噪、识别放进同一个 C++ 容器。推理服务不进容器。
5. 参数回调：运行中改音量和 VAD 模式时，用 `add_on_set_parameters_callback` 真正生效。
6. `ros2 bag`：回放一次识别结果，代替反复对着麦克风测。
7. `/asr_result` 从 `std_msgs::msg::String` 换成 `med_agent_interfaces::msg::AsrResult`。

## 记录表

| 日期 | 知识点 | 项目里的用法 | 落点 | 尚未做到 |
| --- | --- | --- | --- | --- |
| 2026-12-08 | 话题、参数、QoS 持久性、接口包、ament_cmake | 见上文，学习与重构以 C++ 为准 | `src/med_agent_cpp`、`src/interfaces` | 执行器回调组、动作、生命周期、组件、bag、参数回调 |
| 2026-12-08 | 本地推理与节点分离 | `llama-server` 是独立 C++ 进程，节点只走 HTTP | `scripts/start_llama_server.sh` | 用 C++ HTTP 客户端替换现有调用方 |
| 2026-12-08 | C++ 对话与健康节点 | Agent 通过 ROS 话题对话，健康分析服务由生成接口提供；健康运行时发布告警和时间线事件 | `src/med_agent_cpp/src/nodes/agent_node.cpp`、`health_analysis_node.cpp`、`health_runtime_node.cpp` | Agent 的 HITL 结果持久化与重启恢复；健康阈值、事件聚合、用药安全规则仍未达到 Python 等价；TTS、Web、RAG 管理、视觉和 OTA 尚未迁移 |

## C++ 全量迁移当前状态

启动图已将 Agent、健康分析和健康运行时改为 C++ 可执行文件（若安装空间缺少对应二进制，健康节点仍会按现有 launch 逻辑省略）。这是迁移中的第一段，不代表功能等价已完成。ASR 主链路和底层音频/相机库原本已有 C++ 实现；仍待迁移和逐项对照的节点包括 Piper TTS 与播放控制、Web/Socket.IO 控制端、RAG/Milvus/图谱与知识库原子切换、完整视觉桥接、OTA 客户端、提醒调度与 vital daemon。

Jetson 上 `med_agent_cpp` 的构建通过。健康运行时节点启动并被 ROS 图发现；健康分析节点在加入接口包运行库路径后启动，ROS 图发现 `/health_parse` 和 `/health_analyze`。尚未以逐项黑盒用例验证这些服务的业务输出，也没有验证本轮新增 Agent 的 DeepSeek、llama-server、RAG、HITL 和 TTS 端到端链路。设备构建日志包含时钟偏差警告；迁移结论以目标机运行验证为准，不能据此宣称全功能完成。
