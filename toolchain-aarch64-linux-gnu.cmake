# aarch64 (Jetson / ARM64) 交叉编译工具链
# 用法: cmake -DCMAKE_TOOLCHAIN_FILE=toolchain-aarch64-linux-gnu.cmake -DCMAKE_SYSROOT=<sysroot>
# 或导出环境变量 ROS2_SYSROOT 后调用。
#
# 关键: 不再硬编码 /usr/aarch64-linux-gnu，sysroot 通过 -DCMAKE_SYSROOT= 或
# 环境变量 ROS2_SYSROOT 传入，从而同时支持:
#   - Debian multiarch sysroot (/usr/aarch64-linux-gnu)
#   - 从 Jetson Orin 导出的完整根文件系统 (/path/to/orin-rootfs)
#   - Docker 内的 /sysroot

set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR aarch64)

# ---- SYSROOT 解析 (优先命令行, 其次环境变量, 最后 Debian 默认) ----
if(CMAKE_SYSROOT)
  # 已由 -DCMAKE_SYSROOT= 指定, 保持不变
elseif(DEFINED ENV{ROS2_SYSROOT} AND NOT "$ENV{ROS2_SYSROOT}" STREQUAL "")
  set(CMAKE_SYSROOT "$ENV{ROS2_SYSROOT}")
else()
  set(CMAKE_SYSROOT "/usr/aarch64-linux-gnu")
endif()

set(CMAKE_C_COMPILER aarch64-linux-gnu-gcc)
set(CMAKE_CXX_COMPILER aarch64-linux-gnu-g++)
set(CMAKE_ASM_COMPILER aarch64-linux-gnu-gcc)

# ---- 查找根路径: sysroot 本体 + 其中的 ROS2 安装前缀 ----
set(CMAKE_FIND_ROOT_PATH "${CMAKE_SYSROOT}")
if(EXISTS "${CMAKE_SYSROOT}/opt/ros/humble")
  list(APPEND CMAKE_FIND_ROOT_PATH "${CMAKE_SYSROOT}/opt/ros/humble")
endif()

set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)

# ---- 架构与标准 ----
set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} -march=armv8-a")
set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -march=armv8-a")
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# ---- 三方库路径 (跟随 sysroot, 避免写死主机路径) ----
set(PORTAUDIO_LIB "${CMAKE_SYSROOT}/usr/lib/aarch64-linux-gnu/libportaudio.so"
    CACHE FILEPATH "PortAudio library")
set(PORTAUDIO_INCLUDE "${CMAKE_SYSROOT}/usr/include"
    CACHE PATH "PortAudio headers")

# ---- Vosk / webrtc 也优先在 sysroot 内查找 ----
set(VOSK_LIB_HINTS
    "${CMAKE_SYSROOT}/home/jetson/.local/lib/python3.10/site-packages/vosk"
    "${CMAKE_SYSROOT}/home/jetson/Desktop/med-agent_ws/med-agent/lib/python3.10/site-packages/vosk"
    "${CMAKE_SYSROOT}/usr/lib/aarch64-linux-gnu")
set(WEBRTC_LIB_HINTS "${CMAKE_SYSROOT}/usr/lib/aarch64-linux-gnu")
