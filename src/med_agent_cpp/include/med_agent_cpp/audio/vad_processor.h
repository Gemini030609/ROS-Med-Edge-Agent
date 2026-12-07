#pragma once
#include <cstdint>
#include <memory>

struct VadInst;

namespace med_agent_cpp {

class VADProcessor {
public:
    explicit VADProcessor(int mode = 1);
    ~VADProcessor();

    VADProcessor(const VADProcessor&) = delete;
    VADProcessor& operator=(const VADProcessor&) = delete;
    VADProcessor(VADProcessor&&) noexcept;
    VADProcessor& operator=(VADProcessor&&) noexcept;

    bool is_speech(const int16_t* frame, size_t frame_size, int sample_rate = 16000);
    bool is_valid() const { return handle_ != nullptr; }
    int mode() const { return mode_; }

private:
    VadInst* handle_ = nullptr;
    int mode_ = 1;
};

}  // namespace med_agent_cpp
