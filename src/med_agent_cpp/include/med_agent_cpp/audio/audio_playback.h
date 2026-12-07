#pragma once
#include "med_agent_cpp/common/audio_types.h"
#include <portaudio.h>
#include <string>
#include <memory>
#include <atomic>

namespace med_agent_cpp {

class AudioPlayback {
public:
    AudioPlayback(int sample_rate = 22050, int channels = 1);
    ~AudioPlayback();

    static std::vector<DeviceInfo> enumerate_output_devices();
    static DeviceInfo default_output_device();

    bool open(const std::string& preferred_device = "");
    void close();
    bool is_open() const { return stream_ != nullptr; }

    bool play_wav_file(const std::string& path);
    bool play_samples(const int16_t* samples, size_t num_samples, int sample_rate = 0);

    bool is_playing() const { return playing_.load(); }
    int sample_rate() const { return sample_rate_; }

private:
    int sample_rate_;
    int channels_;
    PaStream* stream_ = nullptr;
    std::atomic<bool> playing_{false};

    static int pa_callback(const void* input, void* output, unsigned long frameCount,
                           const PaStreamCallbackTimeInfo* timeInfo,
                           PaStreamCallbackFlags statusFlags, void* userData);

    bool play_raw(const int16_t* samples, size_t num_samples, int sr);
};

}  // namespace med_agent_cpp
