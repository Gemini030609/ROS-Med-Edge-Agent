/// @file alsa_mmap_player.cpp — ALSA DMA mmap 零拷贝播放实现
///
/// 关键 API 调用序:
///   snd_pcm_open("hw:0,0", SND_PCM_STREAM_PLAYBACK, 0)
///   snd_pcm_set_params(..., SND_PCM_ACCESS_MMAP_INTERLEAVED, ...)
///   snd_pcm_mmap_begin() → DMA buffer writable pointer
///   memcpy(DMA ptr, user pcm, n) → 直接写硬件缓冲区
///   snd_pcm_mmap_commit() → 通知 DMA 控制器发送数据

#include "med_agent_cpp/audio/alsa_mmap_player.h"
#include <cstring>
#include <stdexcept>

namespace med_agent_cpp {

AlsaMmapPlayer::AlsaMmapPlayer() = default;

AlsaMmapPlayer::~AlsaMmapPlayer() {
    close();
}

bool AlsaMmapPlayer::open(const std::string& device,
                            int sample_rate,
                            int channels,
                            unsigned int buffer_time_us) {
    if (handle_) close();

    const char* dev = device.c_str();

    // ---- 打开 PCM 设备 ----
    int err = snd_pcm_open(&handle_, dev, SND_PCM_STREAM_PLAYBACK, 0);
    if (err < 0) {
        handle_ = nullptr;
        return false;
    }

    sample_rate_ = sample_rate;
    channels_ = channels;

    // ---- 配置硬件参数 ----
    snd_pcm_hw_params_t* hw_params;
    snd_pcm_hw_params_alloca(&hw_params);
    snd_pcm_hw_params_any(handle_, hw_params);

    // 启用 mmap 访问 — 这是零拷贝的关键
    err = snd_pcm_hw_params_set_access(handle_, hw_params,
        SND_PCM_ACCESS_MMAP_INTERLEAVED);
    if (err < 0) {
        // Fallback: 设备可能不支持 mmap
        snd_pcm_hw_params_set_access(handle_, hw_params,
            SND_PCM_ACCESS_RW_INTERLEAVED);
    }

    err = snd_pcm_hw_params_set_format(handle_, hw_params,
        SND_PCM_FORMAT_S16_LE);
    if (err < 0) { close(); return false; }

    err = snd_pcm_hw_params_set_channels(handle_, hw_params, channels);
    if (err < 0) { close(); return false; }

    unsigned int rate = sample_rate;
    err = snd_pcm_hw_params_set_rate_near(handle_, hw_params, &rate, nullptr);
    if (err < 0) { close(); return false; }
    sample_rate_ = static_cast<int>(rate);

    // 设置缓冲区大小和 period 大小
    snd_pcm_uframes_t buffer_size = static_cast<snd_pcm_uframes_t>(
        static_cast<uint64_t>(sample_rate) * buffer_time_us / 1000000);
    err = snd_pcm_hw_params_set_buffer_size_near(handle_, hw_params, &buffer_size);
    if (err < 0) { close(); return false; }

    snd_pcm_uframes_t period_size = buffer_size / 4;
    err = snd_pcm_hw_params_set_period_size_near(handle_, hw_params, &period_size, nullptr);
    if (err < 0) { close(); return false; }

    // ---- 应用配置 ----
    err = snd_pcm_hw_params(handle_, hw_params);
    if (err < 0) { close(); return false; }

    // ---- 配置软件参数 ----
    snd_pcm_sw_params_t* sw_params;
    snd_pcm_sw_params_alloca(&sw_params);
    snd_pcm_sw_params_current(handle_, sw_params);

    // 当硬件缓冲区达到 period_size 时自动开始播放
    err = snd_pcm_sw_params_set_start_threshold(handle_, sw_params, period_size);
    if (err < 0) { close(); return false; }

    err = snd_pcm_sw_params(handle_, sw_params);
    if (err < 0) { close(); return false; }

    // ---- 准备设备并启动 ----
    err = snd_pcm_prepare(handle_);
    if (err < 0) { close(); return false; }

    // 启动 PCM 流 (对于 mmap 模式, 必须先 start)
    err = snd_pcm_start(handle_);
    if (err < 0) { close(); return false; }

    return true;
}

void AlsaMmapPlayer::close() {
    if (handle_) {
        snd_pcm_drop(handle_);   // 立即停止, 不 drain
        snd_pcm_close(handle_);
        handle_ = nullptr;
    }
    mmap_area_addr_ = nullptr;
}

snd_pcm_sframes_t AlsaMmapPlayer::mmap_avail() const {
    if (!handle_) return -1;
    return snd_pcm_avail_update(handle_);
}

int AlsaMmapPlayer::write_mmap(const int16_t* pcm_data, size_t num_frames) {
    if (!handle_ || !pcm_data || num_frames == 0) return 0;

    // ---- snd_pcm_mmap_writei: DMA 零拷贝写入 ----
    //
    // 与 snd_pcm_writei 的区别:
    //   snd_pcm_writei → 内核 copy_from_user (拷贝5 的根源)
    //   snd_pcm_mmap_writei → 用户态直接 memcpy 到 DMA mmap 区域
    //
    // mmap 模式下的数据流:
    //   numpy array → snd_pcm_mmap_writei 内部 → mmap_begin
    //   → memcpy(user→DMA area) → mmap_commit → 硬件取数据
    //
    // 这次 memcpy 是将 PCM 搬到 DMA 控制器可访问的物理页,
    // 是物理硬件限制下无法避免的最后一步.
    snd_pcm_sframes_t written = snd_pcm_mmap_writei(
        handle_, pcm_data, static_cast<snd_pcm_uframes_t>(num_frames));

    if (written == -EPIPE) {
        // Underrun: 重新准备设备并重试
        snd_pcm_prepare(handle_);
        snd_pcm_start(handle_);
        written = snd_pcm_mmap_writei(
            handle_, pcm_data, static_cast<snd_pcm_uframes_t>(num_frames));
    } else if (written == -ESTRPIPE) {
        // Suspend/resume
        while ((written = snd_pcm_resume(handle_)) == -EAGAIN)
            ;  // wait
        if (written >= 0) {
            snd_pcm_prepare(handle_);
            snd_pcm_start(handle_);
            written = snd_pcm_mmap_writei(
                handle_, pcm_data, static_cast<snd_pcm_uframes_t>(num_frames));
        }
    }

    if (written < 0) return static_cast<int>(written);
    return static_cast<int>(written);
}

}  // namespace med_agent_cpp
