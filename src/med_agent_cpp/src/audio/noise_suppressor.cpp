#include "med_agent_cpp/audio/noise_suppressor.h"

#include <webrtc/modules/audio_processing/include/audio_processing.h>

#include <algorithm>
#include <cmath>
#include <vector>

namespace med_agent_cpp {

NoiseSuppressor::NoiseSuppressor(int sample_rate, int level)
    : sample_rate_(sample_rate), processor_(webrtc::AudioProcessing::Create()) {
    if (!processor_ || sample_rate_ <= 0 || sample_rate_ % 100 != 0) {
        processor_.reset();
        return;
    }
    const auto strength = static_cast<webrtc::NoiseSuppression::Level>(
        std::clamp(level, 0, 3));
    if (processor_->noise_suppression()->set_level(strength) != 0 ||
        processor_->noise_suppression()->Enable(true) != 0 ||
        processor_->Initialize() != 0) {
        processor_.reset();
    }
}

NoiseSuppressor::~NoiseSuppressor() = default;

bool NoiseSuppressor::process(std::vector<int16_t>& samples) {
    const size_t block = static_cast<size_t>(sample_rate_ / 100);
    if (!processor_ || block == 0 || samples.size() % block != 0) return false;

    const webrtc::StreamConfig mono(sample_rate_, 1);
    std::vector<float> pcm(block);
    for (size_t offset = 0; offset < samples.size(); offset += block) {
        for (size_t i = 0; i < block; ++i)
            pcm[i] = static_cast<float>(samples[offset + i]) / 32768.0f;
        const float* source[] = {pcm.data()};
        float* output[] = {pcm.data()};
        if (processor_->ProcessStream(source, mono, mono, output) != 0) return false;
        for (size_t i = 0; i < block; ++i) {
            const float value = std::clamp(pcm[i] * 32768.0f, -32768.0f, 32767.0f);
            samples[offset + i] = static_cast<int16_t>(std::lrint(value));
        }
    }
    return true;
}

}  // namespace med_agent_cpp
