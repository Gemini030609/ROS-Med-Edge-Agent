#include "med_agent_cpp/audio/audio_playback.h"
#include <portaudio.h>
#include <cstring>
#include <fstream>
#include <vector>
#include <thread>
#include <chrono>

namespace med_agent_cpp {

AudioPlayback::AudioPlayback(int sample_rate, int channels)
    : sample_rate_(sample_rate), channels_(channels) {
    ensure_pa_initialized();
}

AudioPlayback::~AudioPlayback() {
    close();
}

std::vector<DeviceInfo> AudioPlayback::enumerate_output_devices() {
    ensure_pa_initialized();
    std::vector<DeviceInfo> devices;
    int count = Pa_GetDeviceCount();
    if (count < 0) return devices;

    for (int i = 0; i < count; i++) {
        const PaDeviceInfo* info = Pa_GetDeviceInfo(i);
        if (!info || info->maxOutputChannels <= 0) continue;

        DeviceInfo d;
        d.index = i;
        d.name = info->name;
        d.max_input_channels = info->maxInputChannels;
        d.max_output_channels = info->maxOutputChannels;
        d.default_sample_rate = info->defaultSampleRate;
        devices.push_back(d);
    }
    return devices;
}

DeviceInfo AudioPlayback::default_output_device() {
    ensure_pa_initialized();
    int def_idx = Pa_GetDefaultOutputDevice();
    if (def_idx < 0) return DeviceInfo{};
    const PaDeviceInfo* def = Pa_GetDeviceInfo(def_idx);
    if (!def) return DeviceInfo{};
    DeviceInfo d;
    d.index = def_idx;
    d.name = def->name;
    d.max_output_channels = def->maxOutputChannels;
    d.default_sample_rate = def->defaultSampleRate;
    d.is_default_output = true;
    return d;
}

bool AudioPlayback::open(const std::string& preferred_device) {
    close();

    int device_idx = -1;
    int count = Pa_GetDeviceCount();

    if (!preferred_device.empty()) {
        for (int i = 0; i < count; i++) {
            const PaDeviceInfo* info = Pa_GetDeviceInfo(i);
            if (info && info->maxOutputChannels > 0) {
                std::string name(info->name);
                if (name.find(preferred_device) != std::string::npos) {
                    device_idx = i;
                    break;
                }
            }
        }
    }

    if (device_idx < 0) {
        int def_idx = Pa_GetDefaultOutputDevice();
        if (def_idx >= 0) device_idx = def_idx;
    }

    if (device_idx < 0) {
        for (int i = 0; i < count; i++) {
            if (Pa_GetDeviceInfo(i)->maxOutputChannels > 0) {
                device_idx = i;
                break;
            }
        }
    }

    if (device_idx < 0) return false;

    PaStreamParameters params;
    std::memset(&params, 0, sizeof(params));
    params.device = device_idx;
    params.channelCount = channels_;
    params.sampleFormat = paInt16;
    params.suggestedLatency = Pa_GetDeviceInfo(device_idx)->defaultLowOutputLatency;

    PaError err = Pa_OpenStream(&stream_, nullptr, &params,
                                static_cast<double>(sample_rate_),
                                paFramesPerBufferUnspecified,
                                paClipOff, nullptr, nullptr);
    if (err != paNoError) {
        stream_ = nullptr;
        return false;
    }

    return true;
}

void AudioPlayback::close() {
    if (stream_) {
        if (playing_.load()) {
            Pa_StopStream(stream_);
            playing_.store(false);
        }
        Pa_CloseStream(stream_);
        stream_ = nullptr;
    }
}

bool AudioPlayback::play_raw(const int16_t* samples, size_t num_samples, int sr) {
    if (!stream_ || !samples || num_samples == 0) return false;

    int actual_sr = sr > 0 ? sr : sample_rate_;

    // If sample rate differs from opened rate, we need to reopen
    if (actual_sr != sample_rate_ && sr > 0) {
        // For simplicity, just reopen at the new rate
        close();
        sample_rate_ = sr;
        if (!open()) return false;
    }

    PaError err = Pa_StartStream(stream_);
    if (err != paNoError && err != paStreamIsNotStopped) return false;
    playing_.store(true);

    err = Pa_WriteStream(stream_, samples, static_cast<unsigned long>(num_samples));
    if (err != paNoError) {
        playing_.store(false);
        return false;
    }

    // For a blocking output stream, StopStream drains queued samples. The
    // stream remains active until it is stopped, so polling IsStreamActive
    // here waits forever after a successful write.
    err = Pa_StopStream(stream_);
    playing_.store(false);
    return err == paNoError;
}

bool AudioPlayback::play_samples(const int16_t* samples, size_t num_samples, int sample_rate) {
    return play_raw(samples, num_samples, sample_rate);
}

bool AudioPlayback::play_wav_file(const std::string& path) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;

    // Minimal WAV header parser
    char riff[4], wave[4];
    f.read(riff, 4);
    f.ignore(4);  // chunk size
    f.read(wave, 4);

    if (std::strncmp(riff, "RIFF", 4) != 0 || std::strncmp(wave, "WAVE", 4) != 0) {
        return false;
    }

    int wav_sr = sample_rate_;
    int wav_channels = channels_;
    int bits_per_sample = 16;
    uint32_t data_size = 0;

    // Parse chunks
    while (f.good()) {
        char id[4];
        uint32_t size;
        f.read(id, 4);
        if (!f.read(reinterpret_cast<char*>(&size), 4)) break;

        if (std::strncmp(id, "fmt ", 4) == 0) {
            uint16_t fmt_tag, chans, bps;
            uint32_t sr;
            f.read(reinterpret_cast<char*>(&fmt_tag), 2);
            f.read(reinterpret_cast<char*>(&chans), 2);
            f.read(reinterpret_cast<char*>(&sr), 4);
            f.ignore(6);  // byte_rate, block_align
            f.read(reinterpret_cast<char*>(&bps), 2);

            wav_sr = static_cast<int>(sr);
            wav_channels = chans;
            bits_per_sample = bps;

            if (size > 16) f.ignore(size - 16);
        } else if (std::strncmp(id, "data", 4) == 0) {
            data_size = size;
            break;
        } else {
            f.ignore(size);
        }
    }

    if (data_size == 0 || bits_per_sample != 16) return false;

    // Read PCM data
    size_t num_samples = data_size / 2;  // 16-bit
    std::vector<int16_t> pcm(num_samples);
    f.read(reinterpret_cast<char*>(pcm.data()), data_size);

    // If stereo, mix down to mono
    if (wav_channels >= 2) {
        std::vector<int16_t> mono(num_samples / 2);
        for (size_t i = 0; i < mono.size(); i++) {
            int32_t sum = static_cast<int32_t>(pcm[i * 2]) + static_cast<int32_t>(pcm[i * 2 + 1]);
            mono[i] = static_cast<int16_t>(sum / 2);
        }
        return play_raw(mono.data(), mono.size(), wav_sr);
    }

    return play_raw(pcm.data(), num_samples, wav_sr);
}

}  // namespace med_agent_cpp
