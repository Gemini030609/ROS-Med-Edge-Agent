#pragma once
#include "med_agent_cpp/common/audio_types.h"
#include <portaudio.h>
#include <memory>
#include <functional>
#include <atomic>
#include <string>

namespace med_agent_cpp {

class NoiseSuppressor;
class VADProcessor;

class AudioCapturer {
public:
    AudioCapturer(const AudioFormat& format = AudioFormat{});
    ~AudioCapturer();

    static std::vector<DeviceInfo> enumerate_devices();
    static DeviceInfo default_input_device();

    bool open(int device_index = -1);
    void close();
    bool is_open() const { return stream_ != nullptr; }

    std::unique_ptr<AudioBuffer> capture_speech_segment(
        float silence_duration_sec = 1.0f,
        int max_duration_sec = 30);

    bool read_frame(std::vector<int16_t>& frame_out, bool& is_speech_out);

    void set_vad_mode(int mode);
    bool set_noise_suppression(bool enabled, int level = 1);

    using StatusCallback = std::function<void(const std::string&)>;
    void set_status_callback(StatusCallback cb) { status_cb_ = std::move(cb); }

    const AudioFormat& format() const { return format_; }

private:
    AudioFormat format_;
    PaStream* stream_ = nullptr;
    int vad_mode_ = 1;
    std::unique_ptr<NoiseSuppressor> noise_suppressor_;
    std::unique_ptr<VADProcessor> vad_;
    StatusCallback status_cb_;
    int resolve_device_index(int requested) const;
};

}  // namespace med_agent_cpp
