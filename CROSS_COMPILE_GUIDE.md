# med-agent 交叉编译 / 板端部署指南

## 0. 现状与前置约束（重要）

目标：**Jetson Orin（JetPack + CUDA）**，把 med-agent 部署到板端。

当前开发机（本机）实测结论：
- 操作系统是 **Windows + Git Bash（MINGW64）**，**不是 Linux**，且未安装任何 `aarch64-linux-gnu` 交叉工具链。
- **安全策略禁用了 WSL 等系统级工具**，因此无法在本机直接搭 WSL2 交叉编译环境。
- 部分外网可达（`ports.ubuntu.com` 通），但不足以在本机构建完整 ROS2 sysroot。

**结论：本机无法执行真正的交叉编译。** 交叉编译能否成功，取决于是否有一个
**Linux x86_64 编译主机（或放开 WSL 策略后的 WSL2）** 以及一份 **aarch64 ROS2 Humble + JetPack 的 sysroot**。

## 1. 两条可行路径

### 路径 A：真正的交叉编译（你最初的选择）
需要一台 Linux x86_64 主机（或放开策略后的 WSL2），在其中：
1. 安装 `gcc-aarch64-linux-gnu`、`g++-aarch64-linux-gnu`、`cmake`、`colcon`、`qemu-user-static`。
2. 准备 **aarch64 sysroot**（见第 3 节，从你的 Orin 导出最省事）。
3. 用本仓库已准备好的工具链与脚本构建：
   ```bash
   ROS2_SYSROOT=/path/to/orin-sysroot ./scripts/cross_compile_aarch64.sh
   # 含 llama.cpp:
   ROS2_SYSROOT=/sysroot BUILD_LLAMACPP=1 LLAMACPP_DIR=../llama.cpp-master-new \
     ./scripts/cross_compile_aarch64.sh
   ```
   或用 Docker（无需手动装环境）：
   ```bash
   docker build -t med-agent-cross -f Dockerfile.cross .
   docker run --rm -it -v "$PWD":/ws -v /path/to/orin-sysroot:/sysroot:ro \
     med-agent-cross bash -c "cd /ws && ROS2_SYSROOT=/sysroot ./scripts/cross_compile_aarch64.sh"
   ```

### 路径 B：板端原生编译（**强烈推荐先走这条**）
你的 Orin 本身已是 Ubuntu + ROS2 Humble（脚本里 `/opt/ros/humble`、`/home/jetson` 都指向它），
**直接在板子上 `colcon build` 就能编出全部节点**，且天然拥有 JetPack/NvBufSurface/Qt 等全部依赖，
不存在 sysroot 缺失问题。交叉编译只是"不想在慢板子上编译"时的优化。

```bash
# 在 Jetson Orin 上
cd ~/med-agent_ws
source /opt/ros/humble/setup.bash
colcon build --symlink-install
source install/setup.bash
ros2 launch med_agent med_agent.launch.py
```
> 建议：先按路径 B 在板端跑通端到端，再视编译耗时决定是否上路径 A 做持续集成式交叉编译。

## 2. 本次已完成的改造（不依赖编译主机即可落地）

- `toolchain-aarch64-linux-gnu.cmake`：sysroot 改为通过 `-DCMAKE_SYSROOT=` 或
  环境变量 `ROS2_SYSROOT` 传入，不再硬编码 `/usr/aarch64-linux-gnu`；三方库查找跟随 sysroot。
- `scripts/cross_compile_aarch64.sh`：不再 `source` 主机 ROS（那是 x86 的，会污染交叉编译）；
  改为仅依赖 sysroot + toolchain；可选编译 llama.cpp。
- `Dockerfile.cross`：x86_64 交叉编译镜像（含工具链 + colcon），sysroot 运行时挂载。
- `src/med_agent_cpp/CMakeLists.txt`：
  - PortAudio / Vosk / webrtc 路径跟随 sysroot，兼容交叉编译；
  - 删除了硬编码的 `/opt/ros/humble/lib/*.so` 与一长串 `/opt/ros/humble/include/*`，
    改为 `find_library`/`find_path` 在 sysroot 内查找；
  - 新增开关 `BUILD_NV_CAMERA`（默认 ON）与 `BUILD_DASHBOARD`（默认 ON）：
    交叉编译若缺少 JetPack / Qt 的 aarch64 库，可用
    `-DBUILD_NV_CAMERA=OFF -DBUILD_DASHBOARD=OFF` 先编出核心 `asr_cpp_node`。

> 注意：上述 CMake 改造尚未在任何编译器上验证（本机无法编译），请在 Linux 编译主机或 Orin 上首次构建时关注报错。

## 3. 如何获取 aarch64 sysroot（路径 A 需要）

最稳妥：从你的 Jetson Orin 直接导出根文件系统（含 ROS2 + JetPack）。
在 **Orin** 上执行：
```bash
cd /
sudo tar czpf ~/orin-sysroot.tar.gz \
  --exclude=./proc --exclude=./sys --exclude=./dev \
  --exclude=./mnt --exclude=./media \
  ./opt/ros/humble ./usr ./lib ./home/jetson
```
拷贝 `orin-sysroot.tar.gz` 到编译机，解压为 `$ROS2_SYSROOT` 即可。

（NVIDIA 官方也提供 JetPack SDK Manager 生成 target fs，但上述导出法最省事、最贴合你已有的环境。）

## 4. Python 依赖（aarch64）

Python 节点（llm/tts/rag_manager/...）依赖 `med-agent` 虚拟环境，其中的 `.so` 必须是 aarch64。
- **交叉编译主机上重建 venv 较麻烦**（需 qemu 跑 aarch64 pip）；
- **推荐直接在 Orin 上** `python -m venv med-agent && pip install -r requirements`（或用 README_DAILY.md 的清华源安装命令）。

## 5. 下一步

请确认采用哪条路径 / 提供哪种编译宿主：
1. 放开本机 WSL 策略，或提供一台 Linux x86_64 编译机 → 走路径 A（用已准备好的 Dockerfile/脚本）；
2. 直接在 Jetson Orin 上原生编译 → 走路径 B（最快拿到可运行产物）；
3. 先把 JetPack 专有库（NvBufSurface）相关节点在交叉编译中跳过，验证核心链路。

如需，我可以把 Python 依赖整理成 `requirements.txt`，或把交叉编译做成一键 `Makefile`。
