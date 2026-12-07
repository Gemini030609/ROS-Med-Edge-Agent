#include "med_agent_cpp/audio/vad_processor.h"

extern "C" {
struct VadInst;
VadInst* WebRtcVad_Create();
void WebRtcVad_Free(VadInst* handle);
int WebRtcVad_Init(VadInst* handle);
int WebRtcVad_set_mode(VadInst* handle, int mode);
int WebRtcVad_Process(VadInst* handle, int fs, const int16_t* audio_frame, size_t frame_length);
int WebRtcVad_ValidRateAndFrameLength(int rate, size_t frame_length);
}

namespace med_agent_cpp {

VADProcessor::VADProcessor(int mode) : mode_(mode) {
    handle_ = WebRtcVad_Create();
    if (handle_) {
        if (WebRtcVad_Init(handle_) != 0) {
            WebRtcVad_Free(handle_);
            handle_ = nullptr;
        } else {
            WebRtcVad_set_mode(handle_, mode);
        }
    }
}

VADProcessor::~VADProcessor() {
    if (handle_) WebRtcVad_Free(handle_);
}

VADProcessor::VADProcessor(VADProcessor&& other) noexcept
    : handle_(other.handle_), mode_(other.mode_) {
    other.handle_ = nullptr;
}

VADProcessor& VADProcessor::operator=(VADProcessor&& other) noexcept {
    if (this != &other) {
        if (handle_) WebRtcVad_Free(handle_);
        handle_ = other.handle_;
        mode_ = other.mode_;
        other.handle_ = nullptr;
    }
    return *this;
}

bool VADProcessor::is_speech(const int16_t* frame, size_t frame_size, int sample_rate) {
    if (!handle_) return false;
    if (WebRtcVad_ValidRateAndFrameLength(sample_rate, frame_size) != 0)
        return false;
    return WebRtcVad_Process(handle_, sample_rate, frame, frame_size) == 1;
}

}  // namespace med_agent_cpp
