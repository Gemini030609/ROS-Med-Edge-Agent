#include "med_agent_cpp/asr/vosk_engine.h"
#include "med_agent_cpp/asr/wake_word.h"
#include "med_agent_cpp/asr/barge_in_policy.h"
#include "med_agent_cpp/audio/audio_capture.h"

#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <jsoncpp/json/json.h>

#include <atomic>
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <memory>
#include <mutex>
#include <queue>
#include <string>
#include <unordered_map>
#include <thread>

using namespace std::chrono_literals;

class AsrCppNode : public rclcpp::Node {
public:
    AsrCppNode() : Node("asr_node") {
        session_id_ = "sess-asr-" + std::to_string(
            std::chrono::duration_cast<std::chrono::milliseconds>(
                std::chrono::system_clock::now().time_since_epoch()).count());
        declare_parameter("vosk_model_path", "");
        declare_parameter("mic_index", -1);
        declare_parameter("wake_ack_enabled", true);
        declare_parameter("sample_rate", 16000);
        declare_parameter("vad_mode", 1);
        declare_parameter("noise_suppression_enabled", true);
        declare_parameter("noise_suppression_level", 1);
        declare_parameter("playback_gate_timeout_sec", 60.0);
        declare_parameter("task_gate_timeout_sec", 120.0);
        declare_parameter("followup_window_sec", 8.0);
        declare_parameter("barge_in_decision_timeout_sec", 8.0);
        declare_parameter("barge_in_require_wake_word", true);
        declare_parameter("playback_tail_cooldown_sec", 1.2);
        declare_parameter("test_command", "");

        std::string vosk_path = get_parameter("vosk_model_path").as_string();
        if (vosk_path.empty())
            vosk_path = "/home/jetson/mydata/projects/aibot_project/aibot/asr/data_vosk/vosk-model-small-cn-0.22";
        int mic_idx   = get_parameter("mic_index").as_int();
        int sample_hz = get_parameter("sample_rate").as_int();
        sample_rate_hz_ = static_cast<float>(sample_hz);
        int vad_m     = get_parameter("vad_mode").as_int();
        const bool suppress_noise = get_parameter("noise_suppression_enabled").as_bool();
        const int noise_level = get_parameter("noise_suppression_level").as_int();
        wake_ack_     = get_parameter("wake_ack_enabled").as_bool();
        playback_gate_timeout_ = std::max(0.0, get_parameter("playback_gate_timeout_sec").as_double());
        task_gate_timeout_ = std::max(0.0, get_parameter("task_gate_timeout_sec").as_double());
        followup_window_ = std::max(0.0, get_parameter("followup_window_sec").as_double());
        barge_in_timeout_ = std::max(1.0, get_parameter("barge_in_decision_timeout_sec").as_double());
        barge_in_require_wake_word_ = get_parameter("barge_in_require_wake_word").as_bool();
        playback_tail_cooldown_ = std::max(0.0, get_parameter("playback_tail_cooldown_sec").as_double());

        RCLCPP_INFO(get_logger(), "Loading Vosk: %s", vosk_path.c_str());
        if (!engine_.load_model(vosk_path)) {
            RCLCPP_ERROR(get_logger(), "Vosk load failed");
            return;
        }
        RCLCPP_INFO(get_logger(), "✅ Vosk loaded");

        med_agent_cpp::AudioFormat fmt;
        fmt.sample_rate = sample_hz;
        // WebRTC NS accepts 10 ms PCM blocks; use 20 ms capture frames when enabled.
        fmt.frame_duration_ms = suppress_noise ? 20 : 256;
        capturer_ = std::make_unique<med_agent_cpp::AudioCapturer>(fmt);
        capturer_->set_vad_mode(vad_m);
        if (!capturer_->set_noise_suppression(suppress_noise, noise_level)) {
            RCLCPP_ERROR(get_logger(), "WebRTC noise suppression initialization failed");
            return;
        }
        RCLCPP_INFO(get_logger(), "WebRTC noise suppression: %s, level=%d",
                    suppress_noise ? "on" : "off", noise_level);
        max_silence_frames_ = 12800 / fmt.frame_duration_ms;

        int dev_idx = mic_idx;
        if (dev_idx < 0) {
            int fallback_idx = -1;
            for (const auto& d : med_agent_cpp::AudioCapturer::enumerate_devices()) {
                if (d.max_input_channels <= 0) continue;
                // Prefer PulseAudio first so PortAudio captures from PulseAudio's
                // default source (including module-echo-cancel WebRTC AEC).
                if (d.name.find("pulse") != std::string::npos) {
                    dev_idx = d.index;
                    break;
                }
                if (fallback_idx < 0 &&
                    (d.name.find("default") != std::string::npos ||
                     d.name.find("sysdefault") != std::string::npos)) {
                    fallback_idx = d.index;
                }
            }
            if (dev_idx < 0) dev_idx = fallback_idx;
        }
        if (!capturer_->open(dev_idx)) {
            RCLCPP_ERROR(get_logger(), "Audio device %d open failed", dev_idx);
            return;
        }
        mic_device_index_ = dev_idx;
        RCLCPP_INFO(get_logger(), "✅ Audio device %d @ %dHz", dev_idx, sample_hz);

        asr_pub_  = create_publisher<std_msgs::msg::String>("/asr_result", 5);
        interrupt_pub_ = create_publisher<std_msgs::msg::String>("/asr_interrupt", 5);
        state_pub_ = create_publisher<std_msgs::msg::String>(
            "/voice_interaction_state", rclcpp::QoS(1).reliable().transient_local());
        tts_pub_  = create_publisher<std_msgs::msg::String>("/tts_text_input", 10);
        tts_control_pub_ = create_publisher<std_msgs::msg::String>("/tts_control", 10);
        spoken_text_sub_ = create_subscription<std_msgs::msg::String>(
            "/tts_sentence_input", 20,
            [this](std_msgs::msg::String::SharedPtr msg) {
                if (msg->data.rfind("__STREAM_START__:", 0) == 0) {
                    std::lock_guard<std::mutex> lock(spoken_text_mutex_);
                    recent_tts_text_.clear();
                } else if (msg->data.rfind("__STREAM_", 0) != 0) {
                    std::lock_guard<std::mutex> lock(spoken_text_mutex_);
                    recent_tts_text_ += msg->data;
                    if (recent_tts_text_.size() > 2400)
                        recent_tts_text_.erase(0, recent_tts_text_.size() - 2400);
                }
            });
        task_sub_ = create_subscription<std_msgs::msg::String>(
            "/task_done", 10,
            [this](std_msgs::msg::String::SharedPtr) { /* legacy event; retained for compatibility */ });
        voice_task_sub_ = create_subscription<std_msgs::msg::String>(
            "/voice_task_done", 10,
            [this](std_msgs::msg::String::SharedPtr msg) { on_voice_task_done(msg->data); });
        playback_sub_ = create_subscription<std_msgs::msg::String>(
            "/tts_turn_playback_done", 10,
            [this](std_msgs::msg::String::SharedPtr msg) { on_playback_done(msg->data); });
        mic_control_sub_ = create_subscription<std_msgs::msg::String>(
            "/microphone_control", 10,
            [this](std_msgs::msg::String::SharedPtr msg) {
                if (msg->data != "mute" && msg->data != "unmute") return;
                const bool requested = msg->data == "mute";
                if (muted_requested_.exchange(requested) != requested) {
                    recognition_epoch_.fetch_add(1);
                    if (requested) {
                        resume_tentative();
                        followup_active_ = false;
                        awaiting_idle_command_ = false;
                    }
                }
            });

        RCLCPP_INFO(get_logger(), "========================================");
        RCLCPP_INFO(get_logger(), "C++ ASR Node — zero Python audio");
        RCLCPP_INFO(get_logger(), "Say \"你好你好/您好您好 + command\"");
        RCLCPP_INFO(get_logger(), "========================================");
        ok_ = true;
        publish_state("idle");
    }

    bool is_ok() const { return ok_; }

    void run() {
        const auto test_command = get_parameter("test_command").as_string();
        if (!test_command.empty()) {
            RCLCPP_WARN(get_logger(), "Injecting test command; microphone recognition bypassed");
            send_cmd(test_command);
        }

        std::mutex recognized_mutex;
        std::queue<std::pair<uint64_t, std::string>> recognized;
        std::thread listener([&]() {
            while (rclcpp::ok() && ok_) {
                if (muted_requested_.load()) {
                    if (!capture_muted_.exchange(true)) {
                        capturer_->close();
                        publish_state("muted");
                    }
                    std::this_thread::sleep_for(20ms);
                    continue;
                }
                if (capture_muted_.load()) {
                    if (!capturer_->open(mic_device_index_)) {
                        publish_state("mic_error");
                        std::this_thread::sleep_for(1s);
                        continue;
                    }
                    capture_muted_.store(false);
                    publish_state(busy_.load() ? "processing" : "idle");
                }
                const int64_t drain_until = drain_until_ns_.load();
                if (drain_until > 0 && now_ns() < drain_until) {
                    std::this_thread::sleep_for(30ms);
                    continue;
                }
                const auto epoch = recognition_epoch_.load();
                std::string text = engine_.listen_once_interruptible(*capturer_,
                    [this, epoch](const std::string& p) {
                        RCLCPP_DEBUG(get_logger(), "ASR partial: %s", p.c_str());
                        if (recognition_epoch_.load() != epoch || !busy_.load()) return;
                        if (barge_in_require_wake_word_) {
                            auto [w, _] = med_agent_cpp::strip_wake_prefix(med_agent_cpp::compact_cjk_spaces(p));
                            if (w.empty()) return;
                        } else if (!meaningful_candidate(p)) {
                            return;
                        }
                        pause_tentative();
                    }, nullptr, sample_rate_hz_, max_silence_frames_,
                    [this, epoch]() { return !rclcpp::ok() || muted_requested_.load() ||
                        recognition_epoch_.load() != epoch; },
                    [this, epoch]() {
                        if (!barge_in_require_wake_word_ && recognition_epoch_.load() == epoch && busy_.load())
                            pause_tentative();
                    });
                if (recognition_epoch_.load() != epoch) continue;
                if (text.size() < 2) {
                    resume_tentative();
                    continue;
                }
                std::lock_guard<std::mutex> lock(recognized_mutex);
                recognized.emplace(epoch, std::move(text));
            }
        });

        while (rclcpp::ok() && ok_) {
            try {
                rclcpp::spin_some(
                    std::shared_ptr<rclcpp::Node>(std::shared_ptr<void>(), this));
            } catch (const rclcpp::exceptions::RCLError&) {
                if (rclcpp::ok()) throw;
                break;
            }
            poll_gate();
            if (tentative_pause_.load() &&
                (now_ns() - tentative_started_ns_.load()) / 1e9 >= barge_in_timeout_) {
                recognition_epoch_.fetch_add(1);
                resume_tentative();
            }
            if (followup_active_ && std::chrono::steady_clock::now() >= followup_deadline_) {
                followup_active_ = false;
                publish_state("idle");
            }
            std::queue<std::pair<uint64_t, std::string>> ready;
            {
                std::lock_guard<std::mutex> lock(recognized_mutex);
                ready.swap(recognized);
            }
            while (!ready.empty()) {
                if (!muted_requested_.load() && !capture_muted_.load() &&
                    ready.front().first == recognition_epoch_.load())
                    handle_recognition(ready.front().second);
                ready.pop();
            }
            std::this_thread::sleep_for(20ms);
        }
        listener.join();
    }

private:
    void handle_recognition(const std::string& raw) {
        if (muted_requested_.load() || capture_muted_.load()) return;
        const auto text = med_agent_cpp::repair_reminder_homophone(
            med_agent_cpp::compact_cjk_spaces(raw));
        RCLCPP_INFO(get_logger(), "ASR recognized: %s", text.c_str());
        auto [wake, remainder] = med_agent_cpp::strip_wake_prefix(text);
        if (busy_.load() && wake.empty()) {
            if (barge_in_require_wake_word_) {
                // Prevent self-echo during TTS playback from looping back into the Agent;
                // user can still barge in anytime by saying the wake word ("你好你好 + ...").
                RCLCPP_DEBUG(get_logger(), "Ignored non-wake speech during playback (echo guard): %s", text.c_str());
                resume_tentative();
                return;
            }
            if (meaningful_candidate(text)) {
                tentative_pause_.store(false);
                send_cmd(text, true);
            } else {
                resume_tentative();
            }
            return;
        }
        // Drop residual speaker tail echo right after TTS playback finishes.
        if (!busy_.load() && wake.empty() && playback_tail_cooldown_ > 0.0 &&
            std::chrono::steady_clock::now() < playback_tail_until_ && !meaningful_candidate(text)) {
            RCLCPP_DEBUG(get_logger(), "Ignored post-playback tail echo: %s", text.c_str());
            return;
        }
        if (busy_.load() && !wake.empty() && remainder.empty()) {
            resume_tentative();
            return;
        }
        if (!wake.empty() && !remainder.empty()) {
            tentative_pause_.store(false);
            send_cmd(remainder, busy_.load());
            awaiting_idle_command_ = false;
        } else if (!busy_.load() && followup_active_ && wake.empty() &&
                   std::chrono::steady_clock::now() < followup_deadline_) {
            send_cmd(text);
        } else if (!busy_.load() && awaiting_idle_command_ &&
                   std::chrono::steady_clock::now() < command_deadline_) {
            send_cmd(text);
            awaiting_idle_command_ = false;
        } else if (!busy_.load() && !wake.empty()) {
            awaiting_idle_command_ = true;
            command_deadline_ = std::chrono::steady_clock::now() + 15s;
            publish_state("listening");
            if (wake_ack_) publish_tts("我在");
        }
    }

    void send_cmd(const std::string& text, bool interrupt = false) {
        RCLCPP_INFO(get_logger(), "Command to Agent: %s", text.c_str());
        busy_.store(true);
        tentative_pause_.store(false);
        followup_active_ = false;
        awaiting_idle_command_ = false;
        publish_state(interrupt ? "interrupted" : "processing");
        task_done_seen_.store(false);
        sent_at_ = std::chrono::steady_clock::now();
        pending_turn_id_.clear();
        current_input_ = text;
        Json::Value utterance;
        utterance["text"] = text;
        utterance["session_id"] = session_id_;
        auto msg = std_msgs::msg::String();
        msg.data = Json::writeString(Json::StreamWriterBuilder(), utterance);
        if (interrupt) {
            RCLCPP_INFO(get_logger(), "VOICE BARGE-IN");
            interrupt_pub_->publish(msg);
        } else {
            asr_pub_->publish(msg);
        }
    }

    void publish_tts(const std::string& text) {
        auto msg = std_msgs::msg::String();
        msg.data = text;
        tts_pub_->publish(msg);
    }

    void send_tts_control(const std::string& command) {
        std_msgs::msg::String msg;
        msg.data = command;
        tts_control_pub_->publish(msg);
    }

    static Json::Value parse_event(const std::string& body) {
        Json::CharReaderBuilder builder;
        std::unique_ptr<Json::CharReader> reader(builder.newCharReader());
        Json::Value event;
        std::string errors;
        if (!reader->parse(body.data(), body.data() + body.size(), &event, &errors)
                || !event.isObject()) return {};
        return event;
    }

    void on_voice_task_done(const std::string& body) {
        if (!busy_.load()) return;
        const auto event = parse_event(body);
        if (!event["turn_id"].isString() || !event["started_at"].isNumeric()
                || !event["input_text"].isString()
                || !event["tts_expected"].isBool()) return;
        const auto turn_id = event["turn_id"].asString();
        const double started_at = event["started_at"].asDouble();
        const double sent_at = std::chrono::duration<double>(sent_at_.time_since_epoch()).count();
        if (turn_id.empty() || event["input_text"].asString() != current_input_
                || started_at < sent_at) return;
        task_done_seen_.store(true);
        task_done_at_ = std::chrono::steady_clock::now();
        pending_turn_id_ = turn_id;
        if (!event["tts_expected"].asBool()) {
            unlock("no_tts_expected");
            return;
        }
        const auto completed = completed_turns_.find(turn_id);
        if (completed != completed_turns_.end()) {
            const bool success = completed->second;
            completed_turns_.erase(completed);
            unlock(success ? "playback_done" : "playback_error");
        } else RCLCPP_INFO(get_logger(), "Task done; waiting for matching TTS playback");
    }

    void on_playback_done(const std::string& body) {
        const auto event = parse_event(body);
        if (!event["turn_id"].isString() || !event["status"].isString()) return;
        const auto status = event["status"].asString();
        if (status != "done" && status != "error") return;
        const auto turn_id = event["turn_id"].asString();
        if (turn_id.empty()) return;
        if (busy_.load() && task_done_seen_.load() && turn_id == pending_turn_id_) {
            unlock(status == "done" ? "playback_done" : "playback_error");
            return;
        }
        completed_turns_[turn_id] = status == "done";
        if (completed_turns_.size() > 128) completed_turns_.erase(completed_turns_.begin());
    }

    void poll_gate() {
        if (!busy_.load()) return;
        const auto now = std::chrono::steady_clock::now();
        if (!task_done_seen_.load()) {
            if (std::chrono::duration<double>(now - sent_at_).count() >= task_gate_timeout_)
                unlock("task_timeout");
        } else if (std::chrono::duration<double>(now - task_done_at_).count() >= playback_gate_timeout_) {
            unlock("playback_timeout");
        }
    }

    void unlock(const char* reason) {
        if (!busy_.exchange(false)) return;
        // Abort and discard any Vosk recognition buffer accumulated while TTS was playing,
        // and briefly drain speaker/room tail reverb before starting the fresh follow-up epoch.
        if (std::string(reason) == "playback_done") {
            drain_until_ns_.store(now_ns() + 400'000'000LL);
            recognition_epoch_.fetch_add(1);
        }
        resume_tentative();
        task_done_seen_.store(false);
        pending_turn_id_.clear();
        current_input_.clear();
        followup_active_ = followup_window_ > 0.0 &&
            (std::string(reason) == "playback_done" || std::string(reason) == "no_tts_expected");
        if (followup_active_) {
            followup_deadline_ = std::chrono::steady_clock::now() +
                std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                    std::chrono::duration<double>(followup_window_));
        }
        if (std::string(reason) == "playback_done" && playback_tail_cooldown_ > 0.0) {
            playback_tail_until_ = std::chrono::steady_clock::now() +
                std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                    std::chrono::duration<double>(playback_tail_cooldown_));
        }
        publish_state(muted_requested_.load() ? "muted" :
                      (followup_active_ ? "followup" : "idle"));
        RCLCPP_INFO(get_logger(), "=== BACK TO SLEEP (%s) ===", reason);
    }

    void publish_state(const char* phase) {
        Json::Value event;
        event["phase"] = phase;
        event["followup_window_sec"] = followup_window_;
        event["wake_required"] = std::string(phase) != "followup";
        event["microphone_muted"] = std::string(phase) == "muted";
        std_msgs::msg::String msg;
        msg.data = Json::writeString(Json::StreamWriterBuilder(), event);
        state_pub_->publish(msg);
    }

    static int64_t now_ns() {
        return std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now().time_since_epoch()).count();
    }

    bool meaningful_candidate(const std::string& text) {
        std::lock_guard<std::mutex> lock(spoken_text_mutex_);
        return med_agent_cpp::is_meaningful_barge_in(text, recent_tts_text_);
    }

    void pause_tentative() {
        if (tentative_pause_.load() || now_ns() < barge_cooldown_until_ns_.load()) return;
        if (!tentative_pause_.exchange(true)) {
            tentative_started_ns_.store(now_ns());
            send_tts_control("pause");
            publish_state("listening");
        }
    }

    void resume_tentative() {
        if (!tentative_pause_.exchange(false)) return;
        barge_cooldown_until_ns_.store(now_ns() + 2'000'000'000LL);
        send_tts_control("resume");
        publish_state(busy_.load() ? "speaking" : "idle");
    }

    med_agent_cpp::VoskEngine engine_;
    std::unique_ptr<med_agent_cpp::AudioCapturer> capturer_;
    rclcpp::Publisher<std_msgs::msg::String>::SharedPtr asr_pub_;
    rclcpp::Publisher<std_msgs::msg::String>::SharedPtr interrupt_pub_;
    rclcpp::Publisher<std_msgs::msg::String>::SharedPtr state_pub_;
    rclcpp::Publisher<std_msgs::msg::String>::SharedPtr tts_pub_;
    rclcpp::Publisher<std_msgs::msg::String>::SharedPtr tts_control_pub_;
    rclcpp::Subscription<std_msgs::msg::String>::SharedPtr spoken_text_sub_;
    rclcpp::Subscription<std_msgs::msg::String>::SharedPtr task_sub_;
    rclcpp::Subscription<std_msgs::msg::String>::SharedPtr voice_task_sub_;
    rclcpp::Subscription<std_msgs::msg::String>::SharedPtr playback_sub_;
    rclcpp::Subscription<std_msgs::msg::String>::SharedPtr mic_control_sub_;
    std::atomic<bool> muted_requested_{false};
    std::atomic<bool> capture_muted_{false};
    std::atomic<uint64_t> recognition_epoch_{0};
    std::atomic<int64_t> drain_until_ns_{0};
    std::atomic<bool> tentative_pause_{false};
    std::atomic<int64_t> tentative_started_ns_{0};
    std::atomic<int64_t> barge_cooldown_until_ns_{0};
    std::mutex spoken_text_mutex_;
    std::string recent_tts_text_;
    double barge_in_timeout_ = 8.0;
    bool barge_in_require_wake_word_ = true;
    double playback_tail_cooldown_ = 1.2;
    std::chrono::steady_clock::time_point playback_tail_until_{};
    int mic_device_index_ = -1;
    std::atomic<bool> busy_{false};
    std::atomic<bool> task_done_seen_{false};
    std::chrono::steady_clock::time_point sent_at_ = std::chrono::steady_clock::now();
    std::chrono::steady_clock::time_point task_done_at_ = std::chrono::steady_clock::now();
    std::string pending_turn_id_;
    std::string current_input_;
    std::string session_id_;
    std::unordered_map<std::string, bool> completed_turns_;
    bool awaiting_idle_command_ = false;
    bool followup_active_ = false;
    std::chrono::steady_clock::time_point followup_deadline_;
    double followup_window_ = 8.0;
    std::chrono::steady_clock::time_point command_deadline_;
    double playback_gate_timeout_ = 60.0;
    double task_gate_timeout_ = 120.0;
    bool wake_ack_ = true;
    float sample_rate_hz_ = 16000.0f;
    int max_silence_frames_ = 50;
    bool ok_ = false;
};

int main(int argc, char** argv) {
    rclcpp::init(argc, argv);
    auto node = std::make_shared<AsrCppNode>();
    if (!node->is_ok()) return 1;
    node->run();
    if (rclcpp::ok()) rclcpp::shutdown();
    return 0;
}
