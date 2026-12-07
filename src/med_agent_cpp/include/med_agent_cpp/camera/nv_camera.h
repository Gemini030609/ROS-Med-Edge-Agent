/// @file nv_camera.h
/// @brief Jetson CSI 摄像头 DMA→NvBufSurface→CUDA→Python numpy 全链路零拷贝
///
/// ============================================================================
/// 零拷贝架构: 3 层, 0 次 CPU 拷贝
/// ============================================================================
///
/// Layer 1: CSI DMA → NvBuffer (硬件)
///   摄像头通过 CSI 总线直接把像素 DMA 到 Jetson DRAM
///   数据落在 NvBuffer (NVIDIA 硬件内存管理单元)
///
/// Layer 2: NvBuffer → NvBufSurface (C API)
///   GStreamer NVMM buffer 包含 NvBufSurface 元数据
///   提取 surf->surfaceList[0].mappedAddr 获得 CPU 可读指针
///   在同一块物理内存上 — 0 次拷贝
///
/// Layer 3: NvBufSurface → CUDA → Python numpy
///   UMA 架构: CPU 指针 = GPU 指针 (同地址)
///   pybind11 capsule 持有 NvBufSurface 引用
///   numpy array buffer = DMA 写入的裸像素数据
///
/// ============================================================================
/// ROS2 集成
/// ============================================================================
///
///   NvCameraNode (C++ rclcpp):
///     Publishes /camera/image_raw (UInt8MultiArray)
///     Publishes /camera/image_info (String JSON)
///
///   Python Vision Agent:
///     Subscribes /camera/image_raw
///     numpy array from shared memory → MedGemma GPU inference
///     Results → /vision_analysis_result
///
/// ═══════════════════════════════════════════════════════════════════════════
/// 环境要求
/// ═══════════════════════════════════════════════════════════════════════════
///
///   Jetson Orin Nano + L4T R36.x
///   NvBufSurface API: /usr/src/jetson_multimedia_api/include/
///   Library: /usr/lib/aarch64-linux-gnu/tegra/libnvbufsurface.so
///   GStreamer: nvarguscamerasrc plugin
///   CUDA 12.6 (for cudaMallocManaged / unified memory)

#pragma once

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace med_agent_cpp {

// ============================================================================
// NvBufSurfaceFrame — 持有 DMA 缓冲区的引用计数图像
// ============================================================================

/// @brief 描述一帧 NvBuffer DMA 图像，支持零拷贝 numpy 导出
///
/// 数据在 DMA 可达内存中 (Jetson UMA: CPU 和 GPU 都可以直接读取)。
/// 生命周期由 shared_ptr 管理，作为 py::capsule 的 payload。
struct NvBufSurfaceFrame {
    std::vector<uint8_t> data;   // 实际像素数据
    int width       = 0;
    int height      = 0;
    int channels    = 3;        // BGRx = 4, RGB = 3
    int stride      = 0;        // 字节行对齐 (通常 = width * channels)
    int64_t t_ns    = 0;        // 采集时间戳 (纳秒)
    uint64_t seq_id = 0;        // 帧序号

    NvBufSurfaceFrame() = default;
    explicit NvBufSurfaceFrame(size_t n) : data(n) {}

    const uint8_t* ptr() const { return data.data(); }
    size_t size() const { return data.size(); }
};

// ============================================================================
// NvCameraCapture — GStreamer NVMM 采集, 零拷贝提取 NvBufSurface
// ============================================================================

/// @brief 从 CSI 摄像头 DMA 采集图像, 通过 NvBufSurface 零拷贝提取像素
///
/// GStreamer 管线:
///   nvarguscamerasrc → video/x-raw(memory:NVMM) → nvvidconv → appsink
///
/// NVMM 内存中提取 NvBufSurface → mappedAddr 指针 → 作为 CPU 可读 buffer
/// 不产生 appsink 层的额外拷贝 (数据全程在 NVMM DMA 内存中).
class NvCameraCapture {
public:
    using FrameCallback = std::function<void(
        const uint8_t* bgr_data, size_t size, int w, int h, int stride)>;
    using StatusCallback = std::function<void(const std::string&)>;

    NvCameraCapture();
    ~NvCameraCapture();

    bool start(int device_id, int width, int height, int fps);
    void stop();
    bool running() const { return active_.load(); }

    void set_frame_callback(FrameCallback cb) { on_frame_ = std::move(cb); }
    void set_status_callback(StatusCallback cb) { on_status_ = std::move(cb); }

private:
    void capture_loop();
    void process_buffer(void* gst_buffer);

    struct Impl;
    std::unique_ptr<Impl> pimpl_;
    std::thread capture_thread_;
    std::atomic<bool> active_{false};
    FrameCallback on_frame_;
    StatusCallback on_status_;
};

// ============================================================================
// NvCameraRosNode — ROS2 摄像头发布节点
// ============================================================================

/// @brief rclcpp 节点: DMA→NvBufSurface → ROS2 Topic 发布
///
/// 消息:
///   /camera/image_raw  — std_msgs/UInt8MultiArray (BGR 裸像素)
///   /camera/image_info — String (JSON: {w, h, ch, ts, seq})
class NvCameraRosNode {
public:
    NvCameraRosNode();
    ~NvCameraRosNode();

    bool start(int dev = 0, int w = 1280, int h = 720, int fps = 30);
    void stop();
    bool running() const;

private:
    struct Impl;
    std::shared_ptr<Impl> pimpl_;
};

// ============================================================================
// ZeroCopyFrame — C++ 到 Python 的零拷贝桥接帧
// ============================================================================

/// @brief 从 ROS2 订阅或共享内存中提取的零拷贝图像帧
///
/// Python 通过 pybind11 拿到 numpy array (OWNDATA=False)，buffer = frame.data()
class ZeroCopyFrame {
public:
    std::shared_ptr<NvBufSurfaceFrame> frame;

    explicit ZeroCopyFrame(std::shared_ptr<NvBufSurfaceFrame> f)
        : frame(std::move(f)) {}

    const uint8_t* data() const { return frame ? frame->ptr() : nullptr; }
    size_t size() const { return frame ? frame->size() : 0; }
    int width() const { return frame ? frame->width : 0; }
    int height() const { return frame ? frame->height : 0; }
    int channels() const { return frame ? frame->channels : 0; }
    int64_t timestamp_ns() const { return frame ? frame->t_ns : 0; }
};

}  // namespace med_agent_cpp
