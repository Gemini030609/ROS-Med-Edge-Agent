#include "med_agent_cpp/audio/audio_capture.h"
#include "med_agent_cpp/audio/vad_processor.h"
#include "med_agent_cpp/audio/noise_suppressor.h"
#include <portaudio.h>
#include <cstring>
#include <algorithm>

namespace med_agent_cpp {

AudioCapturer::AudioCapturer(const AudioFormat& format)
    : format_(format) {
    ensure_pa_initialized();
    vad_ = std::make_unique<VADProcessor>(vad_mode_);
}

AudioCapturer::~AudioCapturer() {
    close();
}

static std::string pa_device_name(const PaDeviceInfo* info, int) {
    if (!info) return "unknown";
    const char* name = info->name;
    if (!name) return "unknown";

    std::string s(name);

    // Strip everything from " [" onward (PA appends host API info in brackets)
    auto pos = s.find(" [");
    if (pos != std::string::npos) {
        s = s.substr(0, pos);
    }

    // Remove "(hw:X,Y)" pattern
    pos = s.find("(hw:");
    if (pos != std::string::npos) {
        auto end = s.find(")", pos);
        if (end != std::string::npos) {
            s = s.substr(0, pos) + s.substr(end + 1);
        }
    }
    return s;
}

std::vector<DeviceInfo> AudioCapturer::enumerate_devices() {
    ensure_pa_initialized();
    std::vector<DeviceInfo> devices;
    int count = Pa_GetDeviceCount();
    if (count < 0) return devices;

    int def_in_idx = Pa_GetDefaultInputDevice();

    for (int i = 0; i < count; i++) {
        const PaDeviceInfo* info = Pa_GetDeviceInfo(i);
        if (!info) continue;

        DeviceInfo d;
        d.index = i;
        d.name = pa_device_name(info, i);
        d.max_input_channels = info->maxInputChannels;
        d.max_output_channels = info->maxOutputChannels;
        d.default_sample_rate = info->defaultSampleRate;
        d.is_default_input = (i == def_in_idx);
        d.is_default_output = false;
        devices.push_back(d);
    }
    return devices;
}

DeviceInfo AudioCapturer::default_input_device() {
    ensure_pa_initialized();
    int def_idx = Pa_GetDefaultInputDevice();
    if (def_idx < 0) return DeviceInfo{};
    const PaDeviceInfo* def = Pa_GetDeviceInfo(def_idx);
    if (!def) return DeviceInfo{};
    DeviceInfo d;
    d.index = def_idx;
    d.name = pa_device_name(def, def_idx);
    d.max_input_channels = def->maxInputChannels;
    d.max_output_channels = def->maxOutputChannels;
    d.default_sample_rate = def->defaultSampleRate;
    d.is_default_input = true;
    return d;
}

int AudioCapturer::resolve_device_index(int requested) const {
    if (requested >= 0) {
        const PaDeviceInfo* info = Pa_GetDeviceInfo(requested);
        if (info && info->maxInputChannels > 0) return requested;
    }

    int count = Pa_GetDeviceCount();

    // Search for common Linux/ALSA device names in priority order
    const char* preferred[] = {"pulse", "sysdefault", "default", "USB Audio", "alsa_input", nullptr};
    for (const char** p = preferred; *p; ++p) {
        for (int i = 0; i < count; i++) {
            const PaDeviceInfo* info = Pa_GetDeviceInfo(i);
            if (!info || info->maxInputChannels <= 0) continue;
            std::string name = pa_device_name(info, i);
            if (name.find(*p) != std::string::npos) return i;
        }
    }

    // Fallback to system default or first device with input channels
    int def_idx = Pa_GetDefaultInputDevice();
    if (def_idx >= 0) {
        const PaDeviceInfo* def_info = Pa_GetDeviceInfo(def_idx);
        if (def_info && def_info->maxInputChannels > 0) return def_idx;
    }

    for (int i = 0; i < count; i++) {
        const PaDeviceInfo* info = Pa_GetDeviceInfo(i);
        if (info && info->maxInputChannels > 0) return i;
    }

    return -1;
}

bool AudioCapturer::open(int device_index) {
    close();

    int idx = resolve_device_index(device_index);
    if (idx < 0) {
        if (status_cb_) status_cb_("No input device found");
        return false;
    }

    PaStreamParameters params;
    std::memset(&params, 0, sizeof(params));
    params.device = idx;
    params.channelCount = format_.channels;
    params.sampleFormat = paInt16;
    params.suggestedLatency = Pa_GetDeviceInfo(idx)->defaultLowInputLatency;
    params.hostApiSpecificStreamInfo = nullptr;

    PaError err = Pa_OpenStream(&stream_, &params, nullptr,
                                static_cast<double>(format_.sample_rate),
                                static_cast<unsigned long>(format_.frame_size()),
                                paClipOff, nullptr, nullptr);
    if (err != paNoError) {
        if (status_cb_) status_cb_(std::string("Pa_OpenStream error: ") + Pa_GetErrorText(err));
        stream_ = nullptr;
        return false;
    }

    err = Pa_StartStream(stream_);
    if (err != paNoError) {
        if (status_cb_) status_cb_(std::string("Pa_StartStream error: ") + Pa_GetErrorText(err));
        Pa_CloseStream(stream_);
        stream_ = nullptr;
        return false;
    }

    return true;
}

void AudioCapturer::close() {
    if (stream_) {
        Pa_StopStream(stream_);
        Pa_CloseStream(stream_);
        stream_ = nullptr;
    }
}

void AudioCapturer::set_vad_mode(int mode) {
    vad_mode_ = std::max(0, std::min(3, mode));
    vad_ = std::make_unique<VADProcessor>(vad_mode_);
}

bool AudioCapturer::set_noise_suppression(bool enabled, int level) {
    noise_suppressor_.reset();
    if (!enabled) return true;
    if (format_.channels != 1 || format_.frame_size() % (format_.sample_rate / 100) != 0)
        return false;
    noise_suppressor_ = std::make_unique<NoiseSuppressor>(format_.sample_rate, level);
    return noise_suppressor_->is_ready();
}

bool AudioCapturer::read_frame(std::vector<int16_t>& frame_out, bool& is_speech_out) {
    if (!stream_) return false;

    int frame_sz = format_.frame_size();
    frame_out.resize(frame_sz);

    PaError err = Pa_ReadStream(stream_, frame_out.data(),
                                static_cast<unsigned long>(frame_sz));
    if (err != paNoError) return false;

    if (noise_suppressor_ && !noise_suppressor_->process(frame_out)) {
        noise_suppressor_.reset();
        if (status_cb_) status_cb_("Noise suppression failed; using raw microphone audio");
    }

    is_speech_out = vad_ && vad_->is_speech(frame_out.data(), frame_sz, format_.sample_rate);
    return true;
}

std::unique_ptr<AudioBuffer> AudioCapturer::capture_speech_segment(
    float silence_duration_sec, int max_duration_sec) {
    if (!stream_) return nullptr;

    int frame_sz = format_.frame_size();
    int max_silence_frames = std::max(1,
        static_cast<int>(silence_duration_sec * 1000.0f / format_.frame_duration_ms));
    int max_frames = max_duration_sec * 1000 / format_.frame_duration_ms;

    VADProcessor vad(vad_mode_);
    if (!vad.is_valid()) return nullptr;

    auto buffer = std::make_unique<AudioBuffer>(0, format_.sample_rate, format_.channels);
    std::vector<int16_t> frame(frame_sz);

    bool speaking = false;
    int silence_count = 0;
    int total_frames = 0;

    // Wait for speech
    while (total_frames < max_frames && !speaking) {
        PaError err = Pa_ReadStream(stream_, frame.data(),
                                    static_cast<unsigned long>(frame_sz));
        if (err != paNoError) return nullptr;
        total_frames++;

        if (vad.is_speech(frame.data(), frame_sz, format_.sample_rate)) {
            speaking = true;
            buffer->append(frame.data(), frame_sz);
            silence_count = 0;
            if (status_cb_) status_cb_("Speech detected");
        }
    }

    if (!speaking) return nullptr;

    // Capture until trailing silence
    while (total_frames < max_frames && silence_count < max_silence_frames) {
        PaError err = Pa_ReadStream(stream_, frame.data(),
                                    static_cast<unsigned long>(frame_sz));
        if (err != paNoError) break;
        total_frames++;

        buffer->append(frame.data(), frame_sz);

        if (vad.is_speech(frame.data(), frame_sz, format_.sample_rate)) {
            silence_count = 0;
        } else {
            silence_count++;
        }
    }

    // Trim trailing silence frames
    size_t trim_samples = static_cast<size_t>(max_silence_frames * frame_sz);
    if (buffer->size() > trim_samples) {
        buffer->resize(buffer->size() - trim_samples);
    }

    if (status_cb_) {
        status_cb_("Speech segment captured: " +
                   std::to_string(buffer->size() / format_.sample_rate * 1000) + "ms");
    }

    return buffer;
}

}  // namespace med_agent_cpp
