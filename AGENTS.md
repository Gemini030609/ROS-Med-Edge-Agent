# 给后续 Agent

这个仓库是端侧医疗 Agent，也是 ROS 2 学习项目。动手前读 `docs/ros-learning-map.md`。学习和重构以 C++、`rclcpp` 为准，新代码写在 `src/med_agent_cpp`。

- 新功能优先使用地图里「还没用」的 ROS 机制，用 C++ 节点实现，不要再叠一层绕过节点图的私有调用。
- 本地模型留在 `llama-server` 进程，节点只通过 HTTP 调用。
- 用到新的 ROS 机制后，在 `docs/ros-learning-map.md` 的记录表加一行：知识点、项目里的用法、文件落点、还缺什么。
- 话题、服务、参数的名字保持现有图。宿主机路径是 `med_agent_host.launch.py`，不要默认拉起 Jetson 语音和本地模型。
- 密钥只来自环境变量或本地 `.env`。模型权重在 `src/med_agent/MODELS`，不提交。
- 改了 `.msg`、`.srv`、launch 或 `setup.py` 之后要 `colcon build`，运行使用的是 `install/` 里的份额。
