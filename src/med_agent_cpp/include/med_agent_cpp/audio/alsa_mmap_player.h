/// @file alsa_mmap_player.h
/// @brief ALSA mmap 零拷贝播放器 — 直接写入声卡 DMA 环形缓冲区
///
/// ============================================================================
/// 架构: 消除 TTS numpy → ALSA 驱动缓冲 的最后一笔拷贝
/// ============================================================================
///
///  传统路径 (PortAudio Pa_WriteStream):
///    Python numpy PCM
///      → Pa_WriteStream() → snd_pcm_writei() → ALSA lib 内部分配的 DMA 缓冲
///        → memcpy (拷贝5! ~64KB) → DMA 硬件缓冲区 → 扬声器
///
///  mmap 路径 (本模块):
///    Python numpy PCM
///      → snd_pcm_mmap_begin() 获取 DMA 缓冲区的可写指针
///      → 直接 memcpy 到 mmap'd 区域 (这就是 DMA 缓冲区本身!)
///      → snd_pcm_mmap_commit() 通知硬件
///      → DMA → 扬声器
///
///   拷贝次数: 0 (直接写硬件 DMA 区. PortAudio 在中间做的那次 memcpy 被绕过)
///
/// ============================================================================
/// 要求与限制
/// ============================================================================
///
///   必须:
///     - Linux + ALSA (非跨平台)
///     - USB 声卡或板载声卡 card 0 (hw:0,0)
///     - 固定采样率 (默认 22050, 匹配 Piper)
///     - S16_LE interleaved PCM
///
///   不建议:
///     - 多个进程同时打开同一个 ALSA 设备 (会导致 device busy)
///     - 与 PulseAudio 混用 (PA 会独占设备)
///
///   在启动前确保 PulseAudio 释放了 USB 声卡:
///     pactl suspend-sink alsa_output.usb-... 1  或  pasuspender

#pragma once

#include <alsa/asoundlib.h>
#include <atomic>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>

namespace med_agent_cpp {

/// @brief ALSA mmap 零拷贝播放器
///
/// 直接通过 snd_pcm_mmap_writei 把用户态 PCM 数据写入声卡的 DMA 环形缓冲区,
/// 绕过 PortAudio 和 ALSA 驱动的中间缓冲拷贝.
///
/// 生命周期安全:
///   - 析构时自动调用 snd_pcm_close
///   - pybind11 capsule 持有 shared_ptr<AlsaMmapPlayer> 防止悬空指针
class AlsaMmapPlayer {
public:
    AlsaMmapPlayer();
    ~AlsaMmapPlayer();

    // ---- 设备管理 ----

    /// 打开 ALSA 设备并配置 mmap 访问模式
    /// @param device ALSA 设备名 ("hw:0,0", "plughw:0,0", "default")
    /// @param sample_rate 采样率 (Hz)
    /// @param channels 声道数
    /// @param buffer_time_us 缓冲区大小 (微秒, 默认 100ms)
    bool open(const std::string& device = "hw:0,0",
              int sample_rate = 22050,
              int channels = 1,
              unsigned int buffer_time_us = 100000);

    /// 关闭 ALSA 设备
    void close();

    bool is_open() const { return handle_ != nullptr; }
    int sample_rate() const { return sample_rate_; }

    // ---- mmap 零拷贝写入 ----

    /// 直接写入 PCM 数据到 ALSA 硬件 DMA 缓冲区 (零拷贝)
    ///
    /// @param pcm_data int16 PCM 裸指针
    /// @param num_frames 帧数 (每帧 = channels 个 sample)
    /// @return 实际写入的帧数, <0 表示错误
    int write_mmap(const int16_t* pcm_data, size_t num_frames);

    /// 获取 DMA 缓冲区的可写区域 (用于 pybind11 numpy 零拷贝)
    ///
    /// @return (frames_available) — 可写帧数
    ///         需要调用者通过 get_mmap_ptr() 获取写指针
    snd_pcm_sframes_t mmap_avail() const;

    /// 获取 DMA 映射区起始指针 (仅在 mmap_begin 之后有效)
    const void* mmap_area_addr() const { return mmap_area_addr_; }

private:
    snd_pcm_t* handle_ = nullptr;
    int sample_rate_ = 22050;
    int channels_ = 1;
    const void* mmap_area_addr_ = nullptr;
};

}  // namespace med_agent_cpp
