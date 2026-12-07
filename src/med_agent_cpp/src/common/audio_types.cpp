#include "med_agent_cpp/common/audio_types.h"
#include <portaudio.h>
#include <fstream>
#include <cstring>
#include <mutex>

namespace med_agent_cpp {

namespace {
std::once_flag g_pa_init_flag;
}

void ensure_pa_initialized() {
    std::call_once(g_pa_init_flag, [] {
        Pa_Initialize();
    });
}

AudioBuffer::AudioBuffer(size_t total_samples, int sample_rate, int channels)
    : samples_(total_samples, 0), sample_rate(sample_rate), channels(channels) {}

void AudioBuffer::append(const int16_t* src, size_t n) {
    samples_.insert(samples_.end(), src, src + n);
}

static void write_le_u32(std::ofstream& f, uint32_t v) {
    f.put(static_cast<uint8_t>(v & 0xFF));
    f.put(static_cast<uint8_t>((v >> 8) & 0xFF));
    f.put(static_cast<uint8_t>((v >> 16) & 0xFF));
    f.put(static_cast<uint8_t>((v >> 24) & 0xFF));
}

static void write_le_u16(std::ofstream& f, uint16_t v) {
    f.put(static_cast<uint8_t>(v & 0xFF));
    f.put(static_cast<uint8_t>((v >> 8) & 0xFF));
}

bool AudioBuffer::save_wav(const std::string& path) const {
    if (samples_.empty()) return false;

    std::ofstream f(path, std::ios::binary);
    if (!f) return false;

    uint32_t sample_rate_u32 = static_cast<uint32_t>(sample_rate);
    uint32_t byte_rate = sample_rate_u32 * channels * 2;
    uint16_t block_align = channels * 2;
    uint16_t bits_per_sample_u16 = 16;
    uint32_t data_size = static_cast<uint32_t>(samples_.size() * sizeof(int16_t));
    uint32_t chunk_size = 36 + data_size;

    f.write("RIFF", 4);
    write_le_u32(f, chunk_size);
    f.write("WAVE", 4);

    f.write("fmt ", 4);
    write_le_u32(f, 16);
    write_le_u16(f, 1);  // PCM
    write_le_u16(f, static_cast<uint16_t>(channels));
    write_le_u32(f, sample_rate_u32);
    write_le_u32(f, byte_rate);
    write_le_u16(f, block_align);
    write_le_u16(f, bits_per_sample_u16);

    f.write("data", 4);
    write_le_u32(f, data_size);
    f.write(reinterpret_cast<const char*>(samples_.data()), data_size);

    return f.good();
}

}  // namespace med_agent_cpp
