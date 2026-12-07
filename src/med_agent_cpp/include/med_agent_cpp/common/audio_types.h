#pragma once
#include <cstdint>
#include <cstring>
#include <vector>
#include <string>

namespace med_agent_cpp {

// Ensure PortAudio is initialized (safe to call multiple times, idempotent)
void ensure_pa_initialized();

struct DeviceInfo {
    int index = -1;
    std::string name;
    int max_input_channels = 0;
    int max_output_channels = 0;
    double default_sample_rate = 0.0;
    bool is_default_input = false;
    bool is_default_output = false;
};

struct AudioFormat {
    int sample_rate = 16000;
    int channels = 1;
    int bits_per_sample = 16;
    int frame_duration_ms = 30;

    int frame_size() const { return sample_rate * frame_duration_ms / 1000; }
    int bytes_per_frame() const { return frame_size() * (bits_per_sample / 8) * channels; }
};

class AudioBuffer {
public:
    AudioBuffer() = default;
    AudioBuffer(size_t total_samples, int sample_rate, int channels = 1);

    const int16_t* data() const { return samples_.data(); }
    int16_t* data() { return samples_.data(); }
    size_t size() const { return samples_.size(); }
    size_t byte_size() const { return samples_.size() * sizeof(int16_t); }
    bool empty() const { return samples_.empty(); }

    void resize(size_t n) { samples_.resize(n); }
    void append(const int16_t* src, size_t n);
    void clear() { samples_.clear(); }
    std::vector<int16_t>& vec() { return samples_; }
    const std::vector<int16_t>& vec() const { return samples_; }

    int sample_rate = 16000;
    int channels = 1;

    bool save_wav(const std::string& path) const;

private:
    std::vector<int16_t> samples_;
};

}  // namespace med_agent_cpp
