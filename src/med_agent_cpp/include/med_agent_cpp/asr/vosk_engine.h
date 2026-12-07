#pragma once
#include "med_agent_cpp/common/audio_types.h"
#include <cstdint>
#include <functional>
#include <memory>
#include <string>

namespace med_agent_cpp {

class AudioCapturer;  // forward decl — full include in .cpp

// Thin C++ wrapper around Vosk C API (libvosk.so).
// Audio data is passed as raw int16* pointers — zero Python-bytes copies.
class VoskEngine {
public:
    VoskEngine();
    ~VoskEngine();

    VoskEngine(const VoskEngine&) = delete;
    VoskEngine& operator=(const VoskEngine&) = delete;

    // Load Vosk model from disk. Returns true on success.
    bool load_model(const std::string& model_path);

    // Create a new recognizer for an utterance.
    struct Session {
        void* recognizer = nullptr;  // VoskRecognizer* opaque
        ~Session();
        Session() = default;
        Session(const Session&) = delete;
        Session& operator=(const Session&) = delete;
    };

    std::unique_ptr<Session> new_session(float sample_rate_hz = 16000);

    // Feed raw PCM int16* data. Returns true if Vosk says utterance is complete.
    bool accept_waveform(Session& session, const int16_t* data, int n_samples);

    // Get recognition results
    std::string result(const Session& session) const;
    std::string partial_result(const Session& session) const;
    std::string final_result(const Session& session) const;

    void set_words(Session& session, bool enable);
    void set_partial_words(Session& session, bool enable);
    bool is_loaded() const { return model_ != nullptr; }

    // ---- High-level: full PortAudio → Vosk recognition in C++ (zero Python audio) ----

    using PartialCallback = std::function<void(const std::string& partial_text)>;
    using StatusCallback = std::function<void(const std::string& status)>;
    using SpeechStartCallback = std::function<void()>;

    // Run one utterance: capture audio, feed to Vosk, return final text.
    // Both callbacks are optional and fire from the same thread.
    // Returns empty string if no speech detected.
    std::string listen_once(AudioCapturer& capturer,
                            PartialCallback on_partial = nullptr,
                            StatusCallback on_status = nullptr,
                            float sample_rate_hz = 16000.0f,
                            int max_silence_frames = 50);
    std::string listen_once_interruptible(AudioCapturer& capturer,
                            PartialCallback on_partial,
                            StatusCallback on_status,
                            float sample_rate_hz,
                            int max_silence_frames,
                            std::function<bool()> stop_check,
                            SpeechStartCallback on_speech_start = nullptr);

private:
    void* model_ = nullptr;   // VoskModel* opaque
};

}  // namespace med_agent_cpp
