#pragma once

#include <cstdint>
#include <memory>
#include <vector>

namespace webrtc { class AudioProcessing; }

namespace med_agent_cpp {

// WebRTC noise suppression on consecutive, mono 10 ms PCM frames.
class NoiseSuppressor {
public:
    NoiseSuppressor(int sample_rate, int level);
    ~NoiseSuppressor();
    bool is_ready() const { return static_cast<bool>(processor_); }
    bool process(std::vector<int16_t>& samples);

private:
    int sample_rate_;
    std::unique_ptr<webrtc::AudioProcessing> processor_;
};

}  // namespace med_agent_cpp
