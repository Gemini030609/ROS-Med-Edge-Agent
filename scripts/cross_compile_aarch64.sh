#!/usr/bin/env bash
# med-agent ROS2 交叉编译脚本 (aarch64 / Jetson Orin)
#
# 设计目标:
#   - 不依赖主机(编译机)的 ROS2, 全部从 sysroot 查找 (CMAKE_FIND_ROOT_PATH)
#   - 可在 Linux x86_64 主机 或 Docker 容器内运行
#   - 可选一并交叉编译 llama.cpp 的 llama-server
#
# 前置条件:
#   1) 安装 aarch64 工具链:  gcc-aarch64-linux-gnu g++-aarch64-linux-gnu
#   2) 准备 aarch64 ROS2 Humble sysroot (从 Jetson Orin 导出或 sdkmanager 生成)
#      导出示例(在 Orin 上):
#        cd / && sudo tar czpf ~/orin-sysroot.tar.gz \
#          --exclude=./proc --exclude=./sys --exclude=./dev \
#          --exclude=./mnt --exclude=./media ./opt/ros/humble ./usr ./lib ./home/jetson
#      然后拷到编译机并解压到 $ROS2_SYSROOT
#   3) (可选) 导出 JetPack 专有库 (NvBufSurface 等) 一并放入 sysroot, 否则 nv_camera_node 会被跳过
#
# 用法:
#   ROS2_SYSROOT=/path/to/orin-sysroot ./scripts/cross_compile_aarch64.sh
#   ROS2_SYSROOT=/sysroot BUILD_LLAMACPP=1 LLAMACPP_DIR=../llama.cpp-master-new \
#     ./scripts/cross_compile_aarch64.sh
set -euo pipefail

WORKSPACE_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD_DIR="${WORKSPACE_ROOT}/build_aarch64"
INSTALL_DIR="${WORKSPACE_ROOT}/install_aarch64"
TOOLCHAIN_FILE="${WORKSPACE_ROOT}/toolchain-aarch64-linux-gnu.cmake"

echo "========================================="
echo "  med-agent 交叉编译 (aarch64)"
echo "========================================="
echo "Workspace : $WORKSPACE_ROOT"
echo "Build     : $BUILD_DIR"
echo "Install   : $INSTALL_DIR"
echo "Toolchain : $TOOLCHAIN_FILE"
echo ""

# ---- 工具链可用性 ----
if ! command -v aarch64-linux-gnu-gcc >/dev/null 2>&1; then
    echo "错误: 未找到 aarch64-linux-gnu-gcc, 请先安装 gcc-aarch64-linux-gnu"
    exit 1
fi

# ---- sysroot 必填 ----
if [ -z "${ROS2_SYSROOT:-}" ]; then
    echo "错误: 请设置 ROS2_SYSROOT 指向 aarch64 ROS2 根文件系统"
    echo "  例: ROS2_SYSROOT=/path/to/orin-sysroot $0"
    exit 1
fi
if [ ! -d "$ROS2_SYSROOT" ]; then
    echo "错误: sysroot 目录不存在: $ROS2_SYSROOT"
    exit 1
fi
echo "SYSROOT   : $ROS2_SYSROOT"

mkdir -p "$BUILD_DIR" "$INSTALL_DIR"

# ---- 交叉编译 ROS2 包 (不 source 主机 ROS) ----
echo ""
echo ">>> colcon build med_agent_cpp interfaces"
colcon build \
    --build-base "$BUILD_DIR" \
    --install-base "$INSTALL_DIR" \
    --cmake-args \
        -DCMAKE_TOOLCHAIN_FILE="$TOOLCHAIN_FILE" \
        -DCMAKE_SYSROOT="$ROS2_SYSROOT" \
        -DCMAKE_BUILD_TYPE=Release \
        -DAMENT_ENABLE_TESTING=OFF \
    --packages-select med_agent_cpp interfaces \
    2>&1 | tail -60

# ---- 可选: 交叉编译 llama.cpp -> llama-server ----
if [ "${BUILD_LLAMACPP:-0}" = "1" ]; then
    LLAMACPP_DIR="${LLAMACPP_DIR:-${WORKSPACE_ROOT}/../llama.cpp-master-new}"
    if [ ! -d "$LLAMACPP_DIR" ]; then
        echo "警告: 未找到 llama.cpp 目录: $LLAMACPP_DIR, 跳过"
    else
        echo ""
        echo ">>> cmake build llama.cpp (llama-server)"
        mkdir -p "$LLAMACPP_DIR/build_aarch64"
        cmake -S "$LLAMACPP_DIR" -B "$LLAMACPP_DIR/build_aarch64" \
            -DCMAKE_TOOLCHAIN_FILE="$TOOLCHAIN_FILE" \
            -DCMAKE_SYSROOT="$ROS2_SYSROOT" \
            -DCMAKE_BUILD_TYPE=Release \
            -DGGML_NATIVE=OFF \
            -DBUILD_SHARED_LIBS=OFF \
            -DLLAMA_BUILD_SERVER=ON
        cmake --build "$LLAMACPP_DIR/build_aarch64" -t llama-server -j"$(nproc)"
        mkdir -p "$INSTALL_DIR/llama.cpp/bin"
        cp "$LLAMACPP_DIR/build_aarch64/bin/llama-server" "$INSTALL_DIR/llama.cpp/bin/" 2>/dev/null || true
    fi
fi

echo ""
echo "========================================="
echo "  完成. 产物位于: $INSTALL_DIR"
echo "========================================="
echo "验证架构:"
file "$INSTALL_DIR"/lib/med_agent_cpp/* 2>/dev/null || echo "(无二进制或 file 不可用)"
