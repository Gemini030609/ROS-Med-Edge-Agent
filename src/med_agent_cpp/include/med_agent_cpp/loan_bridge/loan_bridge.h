/// @file loan_bridge.h
/// @brief C++ shared memory → Python numpy 零拷贝桥梁 (pybind11 Capsule + Buffer Protocol)
///
/// ============================================================================
/// 核心: 内存指针如何跨越语言边界 (C++ → Python)
/// ============================================================================
///
///   C++ 侧持有数据 (vector<uint8_t> 或共享内存 mmap)
///        │
///        │  pybind11: 提取裸指针 + 创建 py::capsule (持有 shared_ptr)
///        │
///   Python numpy array
///        │  buffer = C++ 裸指针 ── 零拷贝!
///        │  base = py::capsule ── 生命期守卫
///        │
///   Python del img → GC → capsule 析构 → shared_ptr 释放
///
/// ============================================================================
/// 防止段错误 (Segmentation Fault) 的关键:
/// ============================================================================
///
///   numpy array 持有 capsule → capsule 持有 shared_ptr<LoanedMsgHandle>
///   → LoanedMsgHandle 持有数据 vector
///   → 只要 Python 还引用 numpy, capsule 就活着, vector 就不会被释放
///   → Python GC 时按序: dels numpy → capsule 析构 → shared_ptr 减引用
///   → 引用计数归零 → vector 释放 → 内存归还 OS
///
///   即使 Python 进程崩溃, OS 会回收所有内存 (包括共享内存), 无泄漏.
///
/// ============================================================================
/// 环境要求
/// ============================================================================
///
///   无需 ROS2 (此模块不依赖 rclcpp).
///   可直接在任意 Python 进程中使用.
///   ROS2 集成由现有的 asr_node / tts_node 节点的 DDS 通信处理.
/// ============================================================================

#pragma once

#include <pybind11/pybind11.h>
#include <pybind11/numpy.h>

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace py = pybind11;

namespace med_agent_cpp {

// ============================================================================
// LoanedMsgHandle: 数据生命期守卫
// ============================================================================

struct LoanedMsgHandle {
    std::vector<uint8_t> data;

    explicit LoanedMsgHandle(std::vector<uint8_t>&& d) : data(std::move(d)) {}
    ~LoanedMsgHandle() = default;
    LoanedMsgHandle(const LoanedMsgHandle&) = delete;
    LoanedMsgHandle& operator=(const LoanedMsgHandle&) = delete;

    // 便捷方法: 获取数据裸指针
    const uint8_t* ptr() const { return data.data(); }
    size_t byte_size() const { return data.size(); }
    size_t num_samples() const { return data.size() / sizeof(int16_t); }
};

// ============================================================================
// ZeroCopyBuffer: 单生产者 / 单消费者线程安全缓冲区
// ============================================================================

/// @brief C++ 与 Python 之间的零拷贝数据通道
///
/// 典型用法:
///   C++ 线程:  buf.produce(std::move(pcm_data));
///   Python:    arr = buf.consume_as_numpy(timeout_ms=1000)
///               # arr 是 numpy int16 array, buffer 直指 C++ 内存
class ZeroCopyBuffer {
public:
    explicit ZeroCopyBuffer(size_t max_frames = 4);
    ~ZeroCopyBuffer();

    // ---- Producer API (C++ thread) ----
    /// 写入一帧 PCM 数据. 如果 buffer 满了会阻塞或覆盖最旧的.
    /// @param data int16 PCM samples
    void produce(const std::vector<int16_t>& pcm_samples);
    void produce_raw(std::vector<uint8_t>&& pcm_bytes);

    // ---- Consumer API (Python via pybind11) ----
    /// 阻塞等待最新一帧, 以 numpy int16 array 返回 (零拷贝)
    /// @return numpy array 或 None (超时)
    py::object consume_as_numpy(int timeout_ms = 2000);

    // Stats
    uint64_t produced_count() const { return produced_.load(); }
    uint64_t consumed_count() const { return consumed_.load(); }
    size_t queue_size() const;

private:
    struct Frame {
        std::shared_ptr<LoanedMsgHandle> handle;
        bool ready = false;
    };

    std::vector<Frame> frames_;
    size_t write_idx_ = 0;
    size_t read_idx_ = 0;
    size_t ready_count_ = 0;
    mutable std::mutex mutex_;
    std::condition_variable cv_;
    std::atomic<uint64_t> produced_{0};
    std::atomic<uint64_t> consumed_{0};
};

}  // namespace med_agent_cpp
