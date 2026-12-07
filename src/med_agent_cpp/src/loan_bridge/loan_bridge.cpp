/// @file loan_bridge.cpp — 纯 C++ 实现, 无 ROS2 依赖

#include "med_agent_cpp/loan_bridge/loan_bridge.h"
#include <chrono>
#include <cstring>
#include <stdexcept>

using namespace std::chrono_literals;

namespace med_agent_cpp {

// ============================================================================
// ZeroCopyBuffer
// ============================================================================

ZeroCopyBuffer::ZeroCopyBuffer(size_t max_frames) {
    if (max_frames == 0) max_frames = 1;
    frames_.resize(max_frames);
}

ZeroCopyBuffer::~ZeroCopyBuffer() = default;

void ZeroCopyBuffer::produce(const std::vector<int16_t>& pcm_samples) {
    // 从 int16 PCM 转换为 uint8_t 字节
    std::vector<uint8_t> bytes(pcm_samples.size() * sizeof(int16_t));
    std::memcpy(bytes.data(), pcm_samples.data(), bytes.size());
    produce_raw(std::move(bytes));
}

void ZeroCopyBuffer::produce_raw(std::vector<uint8_t>&& pcm_bytes) {
    auto handle = std::make_shared<LoanedMsgHandle>(std::move(pcm_bytes));
    {
        std::lock_guard lk(mutex_);
        if (ready_count_ == frames_.size()) {
            // Bounded queue: discard the oldest frame when the producer wins.
            frames_[read_idx_].handle.reset();
            frames_[read_idx_].ready = false;
            read_idx_ = (read_idx_ + 1) % frames_.size();
            --ready_count_;
        }
        frames_[write_idx_].handle = handle;
        frames_[write_idx_].ready = true;
        write_idx_ = (write_idx_ + 1) % frames_.size();
        ++ready_count_;
    }
    produced_.fetch_add(1);
    cv_.notify_one();
}

py::object ZeroCopyBuffer::consume_as_numpy(int timeout_ms) {
    auto deadline = std::chrono::steady_clock::now()
                    + std::chrono::milliseconds(timeout_ms);
    std::shared_ptr<LoanedMsgHandle> handle;
    {
        py::gil_scoped_release release;
        std::unique_lock lk(mutex_);
        while (!handle) {
            if (ready_count_ > 0 && frames_[read_idx_].ready && frames_[read_idx_].handle) {
                handle = frames_[read_idx_].handle;
                frames_[read_idx_].handle.reset();
                frames_[read_idx_].ready = false;
                read_idx_ = (read_idx_ + 1) % frames_.size();
                --ready_count_;
                consumed_.fetch_add(1);
            }
            if (handle) break;
            auto status = cv_.wait_for(lk, 100ms);
            if (status == std::cv_status::timeout &&
                std::chrono::steady_clock::now() > deadline) break;
        }
    }
    if (!handle) return py::none();

    // Construct Python objects only after reacquiring the GIL. The capsule
    // owns the C++ buffer while the returned numpy view remains alive.
    auto* heap_handle = new std::shared_ptr<LoanedMsgHandle>(handle);
    auto* cap = PyCapsule_New(
        heap_handle, "zcb",
        [](PyObject* c) {
            delete static_cast<std::shared_ptr<LoanedMsgHandle>*>(
                PyCapsule_GetPointer(c, "zcb"));
        });
    py::capsule pycap(py::reinterpret_steal<py::capsule>(cap));
    return py::array_t<int16_t>(
        {static_cast<ssize_t>(handle->num_samples())},
        {static_cast<ssize_t>(sizeof(int16_t))},
        reinterpret_cast<const int16_t*>(handle->ptr()), pycap);
}

size_t ZeroCopyBuffer::queue_size() const {
    std::lock_guard lk(mutex_);
    return ready_count_;
}

}  // namespace med_agent_cpp
