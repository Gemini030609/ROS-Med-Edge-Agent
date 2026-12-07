#include "med_agent_cpp/asr/vosk_engine.h"
#include "med_agent_cpp/audio/audio_capture.h"
#include <cstdlib>
#include <cstring>

namespace med_agent_cpp {

// ---- Vosk C API (direct link to libvosk.so) ----
extern "C" {
void* vosk_model_new(const char* model_path);
void  vosk_model_free(void* model);
void* vosk_recognizer_new(void* model, float sample_rate);
void  vosk_recognizer_free(void* recognizer);
int   vosk_recognizer_accept_waveform(void* recognizer, const char* data, int length);
int   vosk_recognizer_set_words(void* recognizer, int words);
int   vosk_recognizer_set_partial_words(void* recognizer, int words);
const char* vosk_recognizer_result(void* recognizer);
const char* vosk_recognizer_partial_result(void* recognizer);
const char* vosk_recognizer_final_result(void* recognizer);
}

// Helper: copy Vosk result string (C-owned, must be copied)
static std::string copy_vosk(const char* s) {
    return s ? std::string(s) : std::string();
}

VoskEngine::Session::~Session() {
    if (recognizer) vosk_recognizer_free(recognizer);
}

// ---- VoskEngine ----

VoskEngine::VoskEngine() = default;

VoskEngine::~VoskEngine() {
    if (model_) {
        vosk_model_free(model_);
        model_ = nullptr;
    }
}

bool VoskEngine::load_model(const std::string& model_path) {
    if (model_) {
        vosk_model_free(model_);
        model_ = nullptr;
    }
    model_ = vosk_model_new(model_path.c_str());
    return model_ != nullptr;
}

std::unique_ptr<VoskEngine::Session> VoskEngine::new_session(float sample_rate_hz) {
    auto s = std::make_unique<Session>();
    if (!model_) return s;
    s->recognizer = vosk_recognizer_new(model_, sample_rate_hz);
    if (s->recognizer) {
        vosk_recognizer_set_words(s->recognizer, 1);
        vosk_recognizer_set_partial_words(s->recognizer, 1);
    }
    return s;
}

bool VoskEngine::accept_waveform(Session& session, const int16_t* data, int n_samples) {
    if (!session.recognizer) return false;
    return vosk_recognizer_accept_waveform(
        session.recognizer,
        reinterpret_cast<const char*>(data),
        n_samples * sizeof(int16_t)) == 1;
}

std::string VoskEngine::result(const Session& session) const {
    return copy_vosk(vosk_recognizer_result(session.recognizer));
}

std::string VoskEngine::partial_result(const Session& session) const {
    return copy_vosk(vosk_recognizer_partial_result(session.recognizer));
}

std::string VoskEngine::final_result(const Session& session) const {
    return copy_vosk(vosk_recognizer_final_result(session.recognizer));
}

void VoskEngine::set_words(Session& session, bool enable) {
    if (session.recognizer)
        vosk_recognizer_set_words(session.recognizer, enable ? 1 : 0);
}

void VoskEngine::set_partial_words(Session& session, bool enable) {
    if (session.recognizer)
        vosk_recognizer_set_partial_words(session.recognizer, enable ? 1 : 0);
}

// ---- listen_once: full PortAudio → Vosk in C++, zero Python audio ----

std::string VoskEngine::listen_once(AudioCapturer& capturer,
                                     PartialCallback on_partial,
                                     StatusCallback on_status,
                                     float sample_rate_hz,
                                     int max_silence_frames) {
    return listen_once_interruptible(capturer, on_partial, on_status,
                                     sample_rate_hz, max_silence_frames, {});
}

std::string VoskEngine::listen_once_interruptible(AudioCapturer& capturer,
                                     PartialCallback on_partial,
                                     StatusCallback on_status,
                                     float sample_rate_hz,
                                     int max_silence_frames,
                                     std::function<bool()> stop_check,
                                     SpeechStartCallback on_speech_start) {
    if (!model_) return "";

    auto session = new_session(sample_rate_hz);
    if (!session->recognizer) return "";

    std::string last_partial;
    std::string completed_result;
    int total_frames = 0;
    int frames_without_progress = 0;
    int speech_frames = 0;
    bool speech_started = false;

    if (on_status) on_status("聆听中...");

    while (true) {
        if (stop_check && stop_check()) return "";
        std::vector<int16_t> frame;
        bool is_speech = false;

        if (!capturer.read_frame(frame, is_speech))
            break;

        speech_frames = is_speech ? speech_frames + 1 : 0;
        if (!speech_started && speech_frames >= 3) {
            speech_started = true;
            if (on_speech_start) on_speech_start();
        }

        total_frames++;
        frames_without_progress++;

        // Vosk has its own internal VAD. We don't trust WebRTC VAD here because
        // the frame size (256ms/4096samples) exceeds WebRTC VAD's max (60ms).
        // Instead, we feed all frames to Vosk and let it decide.
        bool is_final = accept_waveform(*session, frame.data(), frame.size());

        // Partial result feedback
        if (!is_final && total_frames % 6 == 0) {
            std::string raw = partial_result(*session);
            // Extract text from Vosk partial JSON: {"partial" : "..."} or {"partial" : ""}
            std::string partial;
            auto pos = raw.find("\"partial\"");
            if (pos != std::string::npos) {
                pos = raw.find('"', pos + 10);
                if (pos != std::string::npos) {
                    auto end = raw.find('"', pos + 1);
                    if (end != std::string::npos) {
                        partial = raw.substr(pos + 1, end - pos - 1);
                    }
                }
            }
            if (!partial.empty() && partial != last_partial) {
                if (on_partial) on_partial(partial);
                last_partial = partial;
                frames_without_progress = 0;
            }
        }

        if (is_final) {
            completed_result = result(*session);
            break;
        }
        if (max_silence_frames > 0 && frames_without_progress >= max_silence_frames)
            break;
    }

    // Parse Vosk JSON result
    std::string json = completed_result.empty() ? final_result(*session) : completed_result;
    if (json.empty()) json = result(*session);

    // Extract "text" field from {"text" : "..."}
    std::string text;
    auto pos = json.find("\"text\"");
    if (pos != std::string::npos) {
        pos = json.find('"', pos + 6);
        if (pos != std::string::npos) {
            auto end = json.find('"', pos + 1);
            if (end != std::string::npos) {
                text = json.substr(pos + 1, end - pos - 1);
            }
        }
    }

    if (on_status) on_status(text.empty() ? "(未检测到语音)" : "识别: " + text);
    return text;
}

}  // namespace med_agent_cpp
