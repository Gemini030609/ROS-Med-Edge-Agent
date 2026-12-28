#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <ament_index_cpp/get_package_share_directory.hpp>
#include "med_agent_cpp/continuity/patent_runtime.h"
#include <jsoncpp/json/json.h>
#include <curl/curl.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cctype>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iomanip>
#include <memory>
#include <regex>
#include <sstream>
#include <string>
#include <thread>
#include <tuple>
#ifndef _WIN32
#include <fcntl.h>
#include <sys/wait.h>
#include <unistd.h>
#endif
#include <unordered_map>
#include <vector>

namespace fs = std::filesystem;
using String = std_msgs::msg::String;

namespace {
size_t append_body(char* data, size_t size, size_t count, void* opaque) {
    auto* output = static_cast<std::string*>(opaque);
    output->append(data, size * count);
    return size * count;
}

struct StreamState {
    std::string raw_buffer;
    std::string line_buffer;
    std::string utf8_pending;
    std::string full_text;
    std::string reasoning_text;
    bool saw_sse = false;
    std::function<void(const std::string&)> on_delta;

    void emit_utf8_safe(const std::string& piece) {
        utf8_pending += piece;
        size_t valid_end = 0;
        for (size_t i = 0; i < utf8_pending.size();) {
            const unsigned char c = static_cast<unsigned char>(utf8_pending[i]);
            size_t width = 1;
            if (c < 0x80) width = 1;
            else if ((c & 0xE0) == 0xC0) width = 2;
            else if ((c & 0xF0) == 0xE0) width = 3;
            else if ((c & 0xF8) == 0xF0) width = 4;
            else {
                // Invalid lead byte: skip 1 byte to avoid stalling
                ++i;
                valid_end = i;
                continue;
            }
            if (i + width > utf8_pending.size()) break;  // incomplete trailing sequence; wait for next chunk
            i += width;
            valid_end = i;
        }
        if (valid_end > 0) {
            std::string ready = utf8_pending.substr(0, valid_end);
            utf8_pending.erase(0, valid_end);
            full_text += ready;
            if (on_delta) on_delta(ready);
        }
    }

    void process_sse_line(std::string line) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.rfind("data:", 0) != 0) return;
        saw_sse = true;
        std::string payload = line.substr(5);
        const auto first = payload.find_first_not_of(" \t");
        if (first == std::string::npos) return;
        payload = payload.substr(first);
        if (payload == "[DONE]") return;
        Json::CharReaderBuilder builder;
        Json::Value chunk;
        std::string errors;
        std::istringstream in(payload);
        if (!Json::parseFromStream(builder, in, &chunk, &errors)) return;
        if (!chunk["choices"].isArray() || chunk["choices"].empty()) return;
        const auto& choice = chunk["choices"][0];
        std::string delta;
        if (choice["delta"].isObject()) {
            if (choice["delta"].isMember("content") && choice["delta"]["content"].isString()) {
                delta = choice["delta"]["content"].asString();
            } else if (choice["delta"].isMember("reasoning_content") && choice["delta"]["reasoning_content"].isString()) {
                reasoning_text += choice["delta"]["reasoning_content"].asString();
            }
        }
        if (!delta.empty()) emit_utf8_safe(delta);
    }

    void flush_tail() {
        if (!line_buffer.empty()) {
            process_sse_line(line_buffer);
            line_buffer.clear();
        }
        if (!utf8_pending.empty()) {
            full_text += utf8_pending;
            if (on_delta) on_delta(utf8_pending);
            utf8_pending.clear();
        }
    }
};

size_t handle_stream_chunk(char* data, size_t size, size_t count, void* opaque) {
    const size_t n = size * count;
    auto* st = static_cast<StreamState*>(opaque);
    st->raw_buffer.append(data, n);
    st->line_buffer.append(data, n);
    size_t nl = 0;
    while ((nl = st->line_buffer.find('\n')) != std::string::npos) {
        std::string line = st->line_buffer.substr(0, nl);
        st->line_buffer.erase(0, nl + 1);
        st->process_sse_line(std::move(line));
    }
    return n;
}

int cancel_stale_request(void* opaque, curl_off_t, curl_off_t, curl_off_t, curl_off_t) {
    auto* state = static_cast<std::pair<std::atomic<uint64_t>*, uint64_t>*>(opaque);
    return state->first->load() == state->second ? 0 : 1;
}

std::string trim(std::string value) {
    const auto first = value.find_first_not_of(" \t\r\n");
    if (first == std::string::npos) return {};
    const auto last = value.find_last_not_of(" \t\r\n");
    return value.substr(first, last - first + 1);
}

bool contains_any(const std::string& text, const std::vector<std::string>& words) {
    return std::any_of(words.begin(), words.end(), [&](const auto& word) {
        return text.find(word) != std::string::npos;
    });
}

std::vector<std::string> sentences(const std::string& text) {
    std::vector<std::string> out;
    std::string part;
    for (size_t i = 0; i < text.size();) {
        unsigned char c = static_cast<unsigned char>(text[i]);
        size_t width = c < 0x80 ? 1 : ((c & 0xE0) == 0xC0 ? 2 : ((c & 0xF0) == 0xE0 ? 3 : 4));
        width = std::min(width, text.size() - i);
        part.append(text, i, width);
        i += width;
        const auto ends_with = [&](const std::string& suffix) {
            return part.size() >= suffix.size() &&
                   part.compare(part.size() - suffix.size(), suffix.size(), suffix) == 0;
        };
        if (part.size() >= 110 || ends_with("。") || ends_with("！") ||
            ends_with("？") || ends_with("；") || ends_with("\n")) {
            auto clean = trim(part);
            if (!clean.empty()) out.push_back(clean);
            part.clear();
        }
    }
    if (!trim(part).empty()) out.push_back(trim(part));
    return out;
}
}  // namespace

class AgentCppNode final : public rclcpp::Node {
public:
    AgentCppNode() : Node("agent_node") {
        declare_parameter("llm_mode", "offline");
        declare_parameter("llama_host", "127.0.0.1");
        declare_parameter("llama_port", 9099);
        declare_parameter("rag_enabled", true);
        declare_parameter("rag_top_k", 2);
        declare_parameter("rag_snippet_bytes", 720);
        declare_parameter("adaptive_rag_enabled", true);
        declare_parameter("max_history_turns", 6);
        declare_parameter("recent_verbatim_turns", 2);
        declare_parameter("context_budget_bytes", 2600);
        declare_parameter("stream_enabled", true);
        declare_parameter("cascade_enabled", true);
        declare_parameter("max_tokens", 256);
        declare_parameter("language", "zh");
        declare_parameter("network_quality", "good");
        declare_parameter("demonstrate_handoff_break", false);
        declare_parameter("lease_ttl_sec", 12.0);
        declare_parameter("associated_device_ttl_sec", 30.0);
        declare_parameter("debug_local_answer", "");
        declare_parameter("kb_root", "");
        declare_parameter("cascade_confidence_min", 0.6);
        declare_parameter("cascade_support_min", 0.8);
        declare_parameter("power_idle_sec", 600.0);
        declare_parameter("power_apply", false);
        declare_parameter("local_brain_pid", 0);
        declare_parameter("local_brain_command", "");
        // Patent 实施例一 schedules reminders directly in the fast loop. The
        // optional HITL gate (docs/HITL设计与接入说明.md) inserts a 45s one-shot
        // confirmation before the reminder reaches reminder_wal.jsonl.
        declare_parameter("hitl_reminder_confirm", false);
        declare_parameter("hitl_ttl_sec", 45.0);

        mode_ = get_parameter("llm_mode").as_string();
        llama_url_ = "http://" + get_parameter("llama_host").as_string() + ":" +
                     std::to_string(get_parameter("llama_port").as_int()) + "/v1/chat/completions";
        rag_enabled_ = get_parameter("rag_enabled").as_bool();
        rag_top_k_ = std::clamp<int64_t>(get_parameter("rag_top_k").as_int(), 1, 8);
        rag_snippet_bytes_ = static_cast<size_t>(std::clamp<int64_t>(get_parameter("rag_snippet_bytes").as_int(), 256, 2400));
        adaptive_rag_enabled_ = get_parameter("adaptive_rag_enabled").as_bool();
        max_history_ = std::clamp<int64_t>(get_parameter("max_history_turns").as_int(), 1, 12);
        recent_verbatim_turns_ = std::clamp<int64_t>(get_parameter("recent_verbatim_turns").as_int(), 1, 6);
        context_budget_bytes_ = static_cast<size_t>(std::clamp<int64_t>(get_parameter("context_budget_bytes").as_int(), 800, 8000));
        stream_enabled_ = get_parameter("stream_enabled").as_bool();
        cascade_enabled_ = get_parameter("cascade_enabled").as_bool();
        max_tokens_ = std::clamp<int64_t>(get_parameter("max_tokens").as_int(), 64, 1024);

        try {
            package_share_ = ament_index_cpp::get_package_share_directory("med_agent");
        } catch (const std::exception& e) {
            RCLCPP_WARN(get_logger(), "med_agent share unavailable: %s", e.what());
        }
        const auto source_root = fs::path(std::getenv("MED_AGENT_WS") ? std::getenv("MED_AGENT_WS") : "");
        if (!source_root.empty()) kb_root_ = source_root / "src/med_agent/knowledge_base";
        if (!fs::exists(kb_root_)) kb_root_ = fs::path(package_share_) / "knowledge_base";
        if (!fs::exists(kb_root_) && fs::exists("/home/jetson/Desktop/med-agent_ws/src/med_agent/knowledge_base"))
            kb_root_ = "/home/jetson/Desktop/med-agent_ws/src/med_agent/knowledge_base";
        const auto kb_override = get_parameter("kb_root").as_string();
        if (!kb_override.empty()) kb_root_ = kb_override;
        load_kb_index();
        load_graph();
        load_medication_rules();

        const auto ros_home = std::getenv("ROS_HOME") ? std::getenv("ROS_HOME") :
                              (std::string(std::getenv("HOME") ? std::getenv("HOME") : ".") + "/.ros");
        runtime_root_ = fs::path(ros_home) / "med_agent_runtime";
        fs::create_directories(runtime_root_);
        reminder_path_ = runtime_root_ / "reminder_wal.jsonl";
        profile_path_ = runtime_root_ / "patient_profile.json";
        load_patient_profile();
        continuity_ = std::make_unique<med_agent_cpp::ContinuityStore>(
            (runtime_root_ / "continuity").string(), get_parameter("lease_ttl_sec").as_double());
        continuity_->register_device("jetson-orin-nano", "edge_voice", "home_care");
        continuity_->set_session("sess-agent-" + std::to_string(std::time(nullptr)));
        power_apply_ = get_parameter("power_apply").as_bool();
        power_idle_sec_ = std::max(0.2, get_parameter("power_idle_sec").as_double());
        local_brain_pid_ = static_cast<int>(get_parameter("local_brain_pid").as_int());
        local_brain_command_ = get_parameter("local_brain_command").as_string();
        hitl_reminder_confirm_ = get_parameter("hitl_reminder_confirm").as_bool();
        hitl_ttl_sec_ = std::max(1.0, get_parameter("hitl_ttl_sec").as_double());
        last_interaction_ = std::chrono::steady_clock::now();
        power_pub_ = create_publisher<String>("/power_state", rclcpp::QoS(1).reliable().transient_local());
        power_wake_sub_ = create_subscription<String>("/power_wake", 10,
            [this](String::ConstSharedPtr msg) { on_interface_wake(msg->data); });
        device_reg_sub_ = create_subscription<String>("/device_register", 10,
            [this](String::ConstSharedPtr msg) { on_device_register(msg->data); });
        device_hb_sub_ = create_subscription<String>("/device_heartbeat", 10,
            [this](String::ConstSharedPtr msg) { on_device_heartbeat(msg->data); });
        power_timer_ = create_wall_timer(std::chrono::milliseconds(500), [this] { on_power_tick(); });
        hitl_timer_ = create_wall_timer(std::chrono::milliseconds(1000), [this] { on_hitl_tick(); });
        net_probe_timer_ = create_wall_timer(std::chrono::seconds(30), [this] { maybe_probe_network(); });

        asr_sub_ = create_subscription<String>("/asr_result", 10,
            [this](String::ConstSharedPtr msg) { on_text(msg->data, false); });
        interrupt_sub_ = create_subscription<String>("/asr_interrupt", 10,
            [this](String::ConstSharedPtr msg) { on_text(msg->data, true); });
        hitl_approval_sub_ = create_subscription<String>("/hitl_approval", 10,
            [this](String::ConstSharedPtr msg) { on_hitl_approval(msg->data); });
        asr_pub_ = create_publisher<String>("/asr_result", 10);
        text_pub_ = create_publisher<String>("/text_response", 10);
        text_stream_pub_ = create_publisher<String>("/text_stream", 50);
        tts_pub_ = create_publisher<String>("/tts_text_input", 10);
        sentence_pub_ = create_publisher<String>("/tts_sentence_input", 20);
        task_done_pub_ = create_publisher<String>("/task_done", 10);
        voice_done_pub_ = create_publisher<String>("/voice_task_done", 10);
        // Keep readiness observable for late-joining dashboards and probes.
        status_pub_ = create_publisher<String>(
            "/edge_agent_status", rclcpp::QoS(1).reliable().transient_local());
        route_pub_ = create_publisher<String>("/edge_route_decision", 10);
        sources_pub_ = create_publisher<String>("/rag_sources", 10);
        capture_pub_ = create_publisher<String>("/capture_request", 10);
        vital_pub_ = create_publisher<String>("/vital_sample", 10);
        reminder_pub_ = create_publisher<String>("/reminder_card", 10);
        display_pub_ = create_publisher<String>("/display_card", 10);
        hitl_pub_ = create_publisher<String>("/hitl_approval_request", rclcpp::QoS(1).transient_local());
        hitl_result_pub_ = create_publisher<String>("/hitl_approval_result", 10);
        trace_pub_ = create_publisher<String>("/continuity_trace", rclcpp::QoS(1).reliable().transient_local());
        timeline_sub_ = create_subscription<String>("/health_event_timeline", 10,
            [this](String::ConstSharedPtr msg) { on_health_timeline(msg->data); });

        publish_status("ready");
        publish_trace();
        if (get_parameter("network_quality").as_string() == "auto") {
            maybe_probe_network();
        }
        RCLCPP_INFO(get_logger(), "C++ Agent ready; llama=%s mode=%s rag=%s(%zu docs) stream=%s kb=%s",
                    llama_url_.c_str(), mode_.c_str(), rag_enabled_ ? "on" : "off",
                    kb_docs_.size(), stream_enabled_ ? "on" : "off", kb_root_.c_str());
    }

private:
    static std::string repair_numeral_bp_homophone(std::string text) {
        // Safely repair Vosk homophones ONLY when immediately following "血压" +
        // Chinese numerals (e.g. "血压一百四是比九十" or "血压一百四石笔比时"
        // -> "血压一百四十比九十"). Never touches phrases like "血压比较时要注意什么".
        const auto bp = text.find("血压");
        if (bp == std::string::npos) return text;
        const std::string digits = "零〇一二两三四五六七八九十百";
        size_t cur = bp + std::string("血压").size();
        const size_t num_start = cur;
        while (cur + 3 <= text.size() && digits.find(text.substr(cur, 3)) != std::string::npos) cur += 3;
        if (cur == num_start) return text;
        std::string tail = text.substr(cur);
        auto replace_prefix = [&](const std::string& from, const std::string& to) {
            if (tail.rfind(from, 0) == 0) {
                tail.replace(0, from.size(), to);
                return true;
            }
            return false;
        };
        replace_prefix("石笔比时", "十比九十") ||
            replace_prefix("石笔", "十比") ||
            replace_prefix("石比", "十比") ||
            replace_prefix("时比", "十比") ||
            replace_prefix("是比", "十比") ||
            replace_prefix("实比", "十比") ||
            replace_prefix("十笔", "十比");
        auto replace_in_tail = [&](const std::string& from, const std::string& to) {
            const auto pos = tail.find(from);
            if (pos != std::string::npos && pos <= 9) tail.replace(pos, from.size(), to);
        };
        replace_in_tail("比就时", "比九十");
        replace_in_tail("比较时", "比九十");
        if (tail.size() >= std::string("比时").size() &&
            tail.compare(tail.size() - std::string("比时").size(), std::string("比时").size(), "比时") == 0) {
            tail.replace(tail.size() - std::string("比时").size(), std::string("比时").size(), "比九十");
        }
        return text.substr(0, cur) + tail;
    }

    void maybe_probe_network() {
        if (get_parameter("network_quality").as_string() != "auto") return;
        if (net_probing_.exchange(true)) return;
        std::thread([this]() {
            const char* base = std::getenv("MED_AGENT_CLOUD_BASE_URL");
            std::string url = base ? std::string(base) : "https://api.deepseek.com/v1/models";
            const auto t0 = std::chrono::steady_clock::now();
            CURL* curl = curl_easy_init();
            std::string quality = "offline";
            double rtt_ms = -1.0;
            if (curl) {
                std::string discard;
                curl_easy_setopt(curl, CURLOPT_URL, url.c_str());
                curl_easy_setopt(curl, CURLOPT_NOBODY, 1L);
                curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 2L);
                curl_easy_setopt(curl, CURLOPT_TIMEOUT, 3L);
                curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
                curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, append_body);
                curl_easy_setopt(curl, CURLOPT_WRITEDATA, &discard);
                const auto rc = curl_easy_perform(curl);
                long http_code = 0;
                curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &http_code);
                curl_easy_cleanup(curl);
                rtt_ms = std::chrono::duration<double, std::milli>(
                    std::chrono::steady_clock::now() - t0).count();
                if (rc == CURLE_OK && http_code > 0) {
                    if (rtt_ms < 350.0) quality = "excellent";
                    else if (rtt_ms < 1500.0) quality = "good";
                    else quality = "weak";
                }
            }
            {
                std::lock_guard<std::mutex> lock(net_mutex_);
                probed_network_quality_ = quality;
                probed_rtt_ms_ = rtt_ms;
            }
            net_probing_.store(false);
        }).detach();
    }

    std::string effective_network_quality() {
        const auto param = get_parameter("network_quality").as_string();
        if (param != "auto") return param;
        std::lock_guard<std::mutex> lock(net_mutex_);
        return probed_network_quality_;
    }

    void on_text(const std::string& raw, bool interrupted) {
        std::string clean = trim(raw);
        std::string session;
        if (!clean.empty() && clean.front() == '{') {
            Json::Value wrapped;
            Json::CharReaderBuilder builder;
            std::string errors;
            std::istringstream input(clean);
            if (Json::parseFromStream(builder, input, &wrapped, &errors) && wrapped.isObject() &&
                wrapped.isMember("text")) {
                clean = trim(wrapped.get("text", "").asString());
                session = wrapped.get("session_id", "").asString();
            }
        }
        clean = repair_numeral_bp_homophone(clean);
        if (clean.empty()) return;
        const bool woke_from_idle = brain_stopped_.load();
        last_interaction_ = std::chrono::steady_clock::now();
        wake_local_brain();
        RCLCPP_INFO(get_logger(), "C++ Agent input bytes=%zu interrupt=%s",
                    clean.size(), interrupted ? "true" : "false");
        std::thread([this, clean, interrupted, session, woke_from_idle]() {
            process(clean, interrupted, session, woke_from_idle);
        }).detach();
    }

    void publish_power(const std::string& phase, const std::string& wake_reason = {}) {
        Json::Value state;
        state["phase"] = phase;
        state["cloud_first"] = phase == "deep_idle";
        state["monitor_interval_sec"] = phase == "deep_idle" ? 30 : 5;
        state["brain_pid"] = local_brain_pid_;
        if (!wake_reason.empty()) state["wake_reason"] = wake_reason;
        power_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), state)));
    }

    void on_interface_wake(const std::string& raw) {
        auto reason = trim(raw);
        if (reason.empty()) reason = "interface";
        last_interaction_ = std::chrono::steady_clock::now();
        if (brain_stopped_.load()) interface_wake_pending_.store(true);
        wake_local_brain(reason);
        RCLCPP_INFO(get_logger(), "Interface wake reason=%s", reason.c_str());
    }

    void on_power_tick() {
#ifndef _WIN32
        // Reap any exited child processes spawned by wake_local_brain to prevent zombies.
        while (::waitpid(-1, nullptr, WNOHANG) > 0) {}
#endif
        const auto since = std::chrono::duration<double>(std::chrono::steady_clock::now() - last_heartbeat_).count();
        if (since >= 5.0) {
            continuity_->heartbeat();
            last_heartbeat_ = std::chrono::steady_clock::now();
        }
        if (!power_apply_ || brain_stopped_) return;
        const auto idle = std::chrono::duration<double>(std::chrono::steady_clock::now() - last_interaction_).count();
        if (idle < power_idle_sec_) return;
#ifndef _WIN32
        if (local_brain_pid_ > 0) ::kill(local_brain_pid_, SIGTERM);
#endif
        brain_stopped_ = true;
        continuity_->consider_power(idle);
        publish_power("deep_idle");
        RCLCPP_INFO(get_logger(), "Power policy stopped local brain pid=%d after %.1fs idle", local_brain_pid_, idle);
    }

    void wake_local_brain(const std::string& reason = "voice") {
        if (!brain_stopped_) return;
#ifndef _WIN32
        if (!local_brain_command_.empty()) {
            const pid_t child = ::fork();
            if (child == 0) {
                ::execl("/bin/sh", "sh", "-c", local_brain_command_.c_str(), static_cast<char*>(nullptr));
                _exit(127);
            }
            if (child > 0) {
                local_brain_pid_ = static_cast<int>(child);
                std::ofstream pid_file(runtime_root_ / "local_brain.pid");
                pid_file << local_brain_pid_ << "\n";
            }
        }
#endif
        brain_stopped_ = false;
        publish_power("awake", reason);
        RCLCPP_INFO(get_logger(), "Power policy reloaded local brain pid=%d", local_brain_pid_);
    }

    void publish_status(const std::string& phase) {
        Json::Value value;
        value["phase"] = phase;
        value["backend"] = "cpp_agent_node";
        value["llm_mode"] = mode_;
        value["rag_enabled"] = rag_enabled_;
        String message;
        message.data = Json::writeString(Json::StreamWriterBuilder(), value);
        status_pub_->publish(message);
    }

    void publish_trace() {
        trace_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), continuity_->trace())));
    }

    void publish_text(const std::string& text, uint64_t generation, bool speak = true,
                      const std::string& spoken = {}, bool keep_current = false,
                      bool tts_already_streamed = false) {
        if (!keep_current && generation != generation_.load()) return;
        const auto speech = spoken.empty() ? text : spoken;
        const std::string turn = std::to_string(generation);
        if (!tts_already_streamed) {
            sentence_pub_->publish(String().set__data("__STREAM_START__:" + turn));
            for (const auto& part : sentences(speech)) {
                if (!keep_current && generation != generation_.load()) break;
                sentence_pub_->publish(String().set__data(part));
            }
            sentence_pub_->publish(String().set__data("__STREAM_END__:" + turn));
        }
        text_pub_->publish(String().set__data(text));
        if (speak && !stream_enabled_ && !tts_already_streamed) tts_pub_->publish(String().set__data(speech));
        task_done_pub_->publish(String().set__data("done"));
        Json::Value done;
        done["turn_id"] = turn;
        done["started_at"] = std::chrono::duration<double>(
            std::chrono::steady_clock::now().time_since_epoch()).count();
        done["input_hash"] = "cpp";
        done["input_text"] = active_input_;
        done["tts_expected"] = speak;
        voice_done_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), done)));
        if (!active_input_.empty()) {
            std::lock_guard<std::mutex> hlk(history_mutex_);
            history_.emplace_back("user", active_input_);
            history_.emplace_back("assistant", text);
            const auto limit = static_cast<size_t>(std::max<int64_t>(max_history_, 1)) * 2;
            if (history_.size() > limit) history_.erase(history_.begin(), history_.end() - static_cast<std::ptrdiff_t>(limit));
        }
        publish_status("idle");
    }

    struct KbDoc {
        std::string filename;
        std::string content;
        std::string snippet;
    };

    void load_kb_index() {
        kb_docs_.clear();
        if (!fs::exists(kb_root_)) return;
        std::error_code ec;
        for (fs::recursive_directory_iterator it(kb_root_, ec), end; it != end && !ec; it.increment(ec)) {
            if (!it->is_regular_file() || it->path().extension() != ".md") continue;
            std::ifstream file(it->path());
            if (!file) continue;
            std::string content((std::istreambuf_iterator<char>(file)), {});
            if (content.empty()) continue;
            std::string snippet = content.size() > rag_snippet_bytes_ ? utf8_prefix(content, rag_snippet_bytes_) : content;
            kb_docs_.push_back({it->path().filename().string(), std::move(content), std::move(snippet)});
        }
    }

    std::string retrieve(const std::string& query, Json::Value& sources) const {
        if (!rag_enabled_ || kb_docs_.empty()) return {};
        std::vector<std::string> unigrams;
        std::vector<std::string> bigrams;
        std::vector<std::string> cjk_chars;
        for (size_t i = 0; i < query.size();) {
            unsigned char c = static_cast<unsigned char>(query[i]);
            size_t width = c < 0x80 ? 1 : ((c & 0xE0) == 0xC0 ? 2 : ((c & 0xF0) == 0xE0 ? 3 : 4));
            if (c >= 0x80) {
                auto ch = query.substr(i, std::min(width, query.size() - i));
                unigrams.push_back(ch);
                cjk_chars.push_back(std::move(ch));
            } else if (std::isalnum(c)) {
                size_t j = i + 1;
                while (j < query.size() && std::isalnum(static_cast<unsigned char>(query[j]))) ++j;
                if (j - i > 1) unigrams.push_back(query.substr(i, j - i));
                i = j;
                continue;
            }
            i += width;
        }
        for (size_t i = 0; i + 1 < cjk_chars.size(); ++i) {
            bigrams.push_back(cjk_chars[i] + cjk_chars[i + 1]);
        }
        struct ScoredDoc {
            size_t rank_score = 0;
            size_t unigram_score = 0;
            size_t idx = 0;
        };
        std::vector<ScoredDoc> scored;
        scored.reserve(kb_docs_.size());
        for (size_t idx = 0; idx < kb_docs_.size(); ++idx) {
            const auto& content = kb_docs_[idx].content;
            size_t uni = 0;
            for (const auto& term : unigrams) {
                size_t pos = 0;
                while ((pos = content.find(term, pos)) != std::string::npos) { ++uni; pos += term.size(); }
            }
            size_t bi = 0;
            for (const auto& bg : bigrams) {
                size_t pos = 0;
                while ((pos = content.find(bg, pos)) != std::string::npos) { ++bi; pos += bg.size(); }
            }
            if (uni || bi) scored.push_back({uni + bi * 4, uni, idx});
        }
        std::sort(scored.begin(), scored.end(), [](const ScoredDoc& a, const ScoredDoc& b) {
            return a.rank_score > b.rank_score;
        });
        std::string context;
        sources = Json::Value(Json::arrayValue);
        for (size_t i = 0; i < std::min<size_t>(scored.size(), rag_top_k_); ++i) {
            const auto& doc = kb_docs_[scored[i].idx];
            std::string snippet = doc.snippet;
            if (doc.content.size() > rag_snippet_bytes_) {
                size_t hit_pos = std::string::npos;
                for (const auto& bg : bigrams) {
                    const auto p = doc.content.find(bg);
                    if (p != std::string::npos) { hit_pos = p; break; }
                }
                if (hit_pos == std::string::npos) {
                    for (const auto& term : unigrams) {
                        const auto p = doc.content.find(term);
                        if (p != std::string::npos) { hit_pos = p; break; }
                    }
                }
                if (hit_pos != std::string::npos && hit_pos > rag_snippet_bytes_ / 2) {
                    size_t start = hit_pos - rag_snippet_bytes_ / 3;
                    while (start < doc.content.size() && (static_cast<unsigned char>(doc.content[start]) & 0xC0) == 0x80) ++start;
                    snippet = utf8_prefix(doc.content.substr(start), rag_snippet_bytes_);
                }
            }
            context += "\n[来源 " + doc.filename + "]\n" + snippet + "\n";
            Json::Value source;
            source["filename"] = doc.filename;
            source["score"] = static_cast<Json::UInt64>(scored[i].unigram_score);
            sources.append(source);
        }
        return context;
    }

    void load_graph() {
        const auto graph_path = kb_root_ / "medical_graph.json";
        if (!fs::is_regular_file(graph_path)) {
            RCLCPP_WARN(get_logger(), "Knowledge graph unavailable: %s", graph_path.c_str());
            return;
        }
        std::ifstream input(graph_path);
        std::string errors;
        Json::CharReaderBuilder builder;
        if (!Json::parseFromStream(builder, input, &graph_data_, &errors) ||
            !graph_data_["entities"].isObject() || !graph_data_["relations"].isArray()) {
            graph_data_.clear();
            RCLCPP_WARN(get_logger(), "Knowledge graph invalid: %s", errors.c_str());
            return;
        }
        RCLCPP_INFO(get_logger(), "Knowledge graph loaded: %u entities, %u relations",
                    graph_data_["entities"].size(), graph_data_["relations"].size());
    }

    std::string graph_context(const std::string& query, Json::Value& sources) const {
        if (!graph_data_.isObject()) return {};
        const auto& entities = graph_data_["entities"];
        const auto& relations = graph_data_["relations"];
        std::vector<std::string> starts;
        for (const auto& id : entities.getMemberNames()) {
            const auto& entity = entities[id];
            bool matched = query.find(entity.get("name", "").asString()) != std::string::npos;
            for (const auto& alias : entity.get("aliases", Json::Value(Json::arrayValue)))
                matched = matched || query.find(alias.asString()) != std::string::npos;
            if (matched) starts.push_back(id);
        }
        if (starts.empty()) return {};

        std::unordered_map<std::string, std::vector<std::pair<std::string, std::string>>> edges;
        for (const auto& relation : relations) {
            if (!relation.isObject()) continue;
            edges[relation.get("source", "").asString()].push_back({
                relation.get("target", "").asString(), relation.get("type", "").asString()});
        }
        std::string context = "\n[知识图谱路径]\n";
        std::unordered_map<std::string, bool> emitted;
        size_t paths = 0;
        for (const auto& start : starts) {
            std::vector<std::tuple<std::string, int, std::string>> queue;
            queue.emplace_back(start, 0, entities[start].get("name", start).asString());
            while (!queue.empty() && paths < 8) {
                auto [current, hop, path] = queue.front();
                queue.erase(queue.begin());
                if (hop >= 2) continue;
                for (const auto& [target, type] : edges[current]) {
                    if (!entities.isMember(target)) continue;
                    const auto target_name = entities[target].get("name", target).asString();
                    const auto next_path = path + " -[" + type + "]-> " + target_name;
                    if (emitted[next_path]) continue;
                    emitted[next_path] = true;
                    context += next_path + "\n";
                    ++paths;
                    queue.emplace_back(target, hop + 1, next_path);
                    if (paths >= 8) break;
                }
            }
        }
        if (paths == 0) return {};
        Json::Value source;
        source["filename"] = "medical_graph.json";
        source["kind"] = "knowledge_graph";
        source["paths"] = static_cast<Json::UInt64>(paths);
        sources.append(source);
        return context;
    }

    struct CompleteMetrics {
        double ttft_ms = 0.0;
        double first_sentence_ms = 0.0;
        double total_ms = 0.0;
        bool streamed_tts = false;
    };

    void publish_stream_delta(uint64_t generation, const std::string& delta, const std::string& partial,
                              bool done, const std::string& target, const CompleteMetrics& metrics) {
        Json::Value ev;
        ev["turn_id"] = std::to_string(generation);
        ev["delta"] = delta;
        ev["partial"] = partial;
        ev["done"] = done;
        ev["target"] = target;
        if (metrics.ttft_ms > 0.0) ev["ttft_ms"] = std::round(metrics.ttft_ms * 10.0) / 10.0;
        if (metrics.first_sentence_ms > 0.0) ev["first_sentence_ms"] = std::round(metrics.first_sentence_ms * 10.0) / 10.0;
        if (done) ev["total_ms"] = std::round(metrics.total_ms * 10.0) / 10.0;
        Json::StreamWriterBuilder wb;
        wb["indentation"] = "";
        wb["emitUTF8"] = true;
        text_stream_pub_->publish(String().set__data(Json::writeString(wb, ev)));
    }

    bool should_skip_rag(const std::string& query) const {
        if (!adaptive_rag_enabled_ || kb_docs_.size() <= 3) return false;
        // Short follow-ups / acknowledgements without medical terms skip lexical RAG to save Prefill latency.
        if (query.size() > 36) return false;
        if (mentions_known_drug(query)) return false;
        if (contains_any(query, {"血压", "血糖", "心率", "用药", "吃药", "降压", "降糖", "头痛", "头晕",
                                 "胸痛", "发烧", "咳嗽", "皮肤", "皮疹", "胃", "肝", "肾", "过敏",
                                 "剂量", "毫克", "mg", "症状", "饮食", "运动", "睡眠", "复查", "检查"})) {
            return false;
        }
        return contains_any(query, {"谢谢", "好的", "明白", "知道了", "嗯", "再说一遍", "继续", "还有吗", "你好"});
    }

    std::string compact_older_history(const std::vector<std::pair<std::string, std::string>>& hist,
                                      size_t begin_idx, size_t end_idx, bool use_cloud) const {
        if (begin_idx >= end_idx) return {};
        std::string summary;
        for (size_t i = begin_idx; i < end_idx; ++i) {
            if (hist[i].first != "user") continue;
            std::string turn_text = hist[i].second;
            if (use_cloud) {
                turn_text = continuity_->redact_originals(med_agent_cpp::sanitize_for_cloud(turn_text).text);
            }
            if (!summary.empty()) summary += "；";
            summary += utf8_prefix(turn_text, 48);
            if (summary.size() >= 280) break;
        }
        if (summary.empty()) return {};
        return "[早期对话语义摘要] 用户此前提及：" + utf8_prefix(summary, 300);
    }

    std::string complete(const std::string& query, const std::string& context, uint64_t generation,
                         bool use_cloud = false, bool stream_tts = false, CompleteMetrics* metrics_out = nullptr) {
        CompleteMetrics metrics;
        const auto t_start = std::chrono::steady_clock::now();
        const bool want_stream = stream_enabled_;
        Json::Value body;
        body["model"] = "local-model";
        body["stream"] = want_stream;
        body["temperature"] = 0.4;
        body["max_tokens"] = static_cast<Json::Int64>(max_tokens_);
        body["chat_template_kwargs"]["enable_thinking"] = false;
        body["messages"] = Json::Value(Json::arrayValue);

        // Take a thread-safe snapshot of history_ before running network/LLM I/O.
        std::vector<std::pair<std::string, std::string>> hist_snap;
        {
            std::lock_guard<std::mutex> hlk(history_mutex_);
            hist_snap = history_;
        }

        // Compute rolling semantic summary for older turns beyond recent_verbatim_turns_
        // and enforce context_budget_bytes_ so ctx=2048 is never silently truncated.
        const auto history_limit = static_cast<size_t>(std::max<int64_t>(max_history_, 1)) * 2;
        const auto history_begin = hist_snap.size() > history_limit ? hist_snap.size() - history_limit : 0;
        const auto verbatim_limit = static_cast<size_t>(std::max<int64_t>(recent_verbatim_turns_, 1)) * 2;
        const auto verbatim_begin = hist_snap.size() > verbatim_limit ? hist_snap.size() - verbatim_limit : history_begin;
        const auto compact_begin = std::min(history_begin, verbatim_begin);
        const std::string older_summary = (verbatim_begin > compact_begin)
            ? compact_older_history(hist_snap, compact_begin, verbatim_begin, use_cloud)
            : std::string();

        size_t used_budget = older_summary.size() + query.size();
        for (size_t idx = verbatim_begin; idx < hist_snap.size(); ++idx) {
            used_budget += hist_snap[idx].second.size();
        }
        std::string budgeted_context = context;
        if (!budgeted_context.empty() && used_budget + budgeted_context.size() > context_budget_bytes_) {
            const size_t avail = context_budget_bytes_ > used_budget + 128
                ? (context_budget_bytes_ - used_budget)
                : 480;
            if (budgeted_context.size() > avail) {
                budgeted_context = utf8_prefix(budgeted_context, avail);
            }
        }

        Json::Value system;
        system["role"] = "system";
        // Keep the leading system instruction 100% static so llama-server --cache-reuse hits the token prefix,
        // while keeping retrieved context in the system message for compatibility with downstream consumers.
        std::string sys_text = "你是运行在端侧的健康助手，不替代医生诊断或开药。只用用户和检索材料支持回答；不确定时明确说明。语音回复请简明扼要、控制在150字以内。";
        if (!older_summary.empty()) sys_text += "\n" + older_summary;
        if (!budgeted_context.empty()) sys_text += "\n" + budgeted_context;
        system["content"] = sys_text;
        body["messages"].append(system);
        for (size_t index = verbatim_begin; index < hist_snap.size(); ++index) {
            Json::Value prior;
            prior["role"] = hist_snap[index].first;
            prior["content"] = use_cloud
                                   ? continuity_->redact_originals(
                                         med_agent_cpp::sanitize_for_cloud(hist_snap[index].second).text)
                                   : hist_snap[index].second;
            body["messages"].append(prior);
        }
        Json::Value user;
        user["role"] = "user";
        user["content"] = query;
        body["messages"].append(user);
        const auto payload = Json::writeString(Json::StreamWriterBuilder(), body);
        std::string cloud_body;
        CURL* curl = curl_easy_init();
        if (!curl) return {};
        struct curl_slist* headers = nullptr;
        headers = curl_slist_append(headers, "Content-Type: application/json");
        headers = curl_slist_append(headers, "Connection: keep-alive");
        if (use_cloud || mode_ == "online") {
            const char* key = std::getenv("DEEPSEEK_API_KEY");
            if (!key) key = std::getenv("MED_AGENT_API_KEY");
            if (!key || key[0] == '\0') {
                curl_slist_free_all(headers);
                curl_easy_cleanup(curl);
                return {};
            }
            const std::string authorization = std::string("Authorization: Bearer ") + key;
            headers = curl_slist_append(headers, authorization.c_str());
            const char* base = std::getenv("MED_AGENT_CLOUD_BASE_URL");
            const char* endpoint = std::getenv("MED_AGENT_CLOUD_MODEL");
            if (endpoint) body["model"] = endpoint;
            cloud_body = Json::writeString(Json::StreamWriterBuilder(), body);
            curl_easy_setopt(curl, CURLOPT_URL, base ? base : "https://api.deepseek.com/v1/chat/completions");
            curl_easy_setopt(curl, CURLOPT_POSTFIELDS, cloud_body.c_str());
        } else {
            curl_easy_setopt(curl, CURLOPT_URL, llama_url_.c_str());
            curl_easy_setopt(curl, CURLOPT_POSTFIELDS, payload.c_str());
        }

        const std::string target_label = (use_cloud || mode_ == "online") ? "cloud" : "local";
        const std::string turn = std::to_string(generation);
        std::string sent_buf;
        bool tts_started = false;
        size_t sent_count = 0;

        auto flush_sentence = [&](const std::string& raw_sent) {
            auto clean = trim(raw_sent);
            if (clean.empty()) return;
            if (use_cloud) clean = continuity_->restore_placeholders(clean);
            if (!tts_started) {
                sentence_pub_->publish(String().set__data("__STREAM_START__:" + turn));
                tts_started = true;
            }
            if (metrics.first_sentence_ms <= 0.0) {
                metrics.first_sentence_ms = std::chrono::duration<double, std::milli>(
                    std::chrono::steady_clock::now() - t_start).count();
            }
            sentence_pub_->publish(String().set__data(clean));
            ++sent_count;
        };

        StreamState stream_state;
        stream_state.on_delta = [&](const std::string& delta) {
            if (generation != generation_.load()) return;
            if (metrics.ttft_ms <= 0.0) {
                metrics.ttft_ms = std::chrono::duration<double, std::milli>(
                    std::chrono::steady_clock::now() - t_start).count();
            }
            publish_stream_delta(generation, delta, stream_state.full_text, false, target_label, metrics);
            if (!stream_tts) return;
            sent_buf += delta;
            auto ends_with = [&](const std::string& suffix) {
                return sent_buf.size() >= suffix.size() &&
                       sent_buf.compare(sent_buf.size() - suffix.size(), suffix.size(), suffix) == 0;
            };
            const bool strong_end = ends_with("。") || ends_with("！") || ends_with("？") ||
                                    ends_with("；") || ends_with("\n") || sent_buf.size() >= 110;
            // Early-flush the very first clause on a comma if >= 24 bytes (~8 Chinese chars)
            // so first-audio latency drops dramatically.
            const bool early_first = (sent_count == 0 && sent_buf.size() >= 24 &&
                                      (ends_with("，") || ends_with("：") || ends_with(",")));
            if (strong_end || early_first) {
                flush_sentence(sent_buf);
                sent_buf.clear();
            }
        };

        curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
        curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, handle_stream_chunk);
        curl_easy_setopt(curl, CURLOPT_WRITEDATA, &stream_state);
        curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 4L);
        curl_easy_setopt(curl, CURLOPT_TIMEOUT, 75L);
        curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
        curl_easy_setopt(curl, CURLOPT_TCP_KEEPALIVE, 1L);
        std::pair<std::atomic<uint64_t>*, uint64_t> progress{&generation_, generation};
        curl_easy_setopt(curl, CURLOPT_XFERINFOFUNCTION, cancel_stale_request);
        curl_easy_setopt(curl, CURLOPT_XFERINFODATA, &progress);
        curl_easy_setopt(curl, CURLOPT_NOPROGRESS, 0L);
        const bool is_local_call = !(use_cloud || mode_ == "online");
        const int max_attempts = is_local_call ? 3 : 1;
        CURLcode code = CURLE_FAILED_INIT;
        long status = 0;
        for (int attempt = 0; attempt < max_attempts; ++attempt) {
            if (attempt > 0) {
                if (generation != generation_.load()) break;
                std::this_thread::sleep_for(std::chrono::milliseconds(400 * attempt));
                if (generation != generation_.load()) break;
                stream_state.raw_buffer.clear();
                stream_state.line_buffer.clear();
                stream_state.utf8_pending.clear();
                stream_state.full_text.clear();
                stream_state.reasoning_text.clear();
                stream_state.saw_sse = false;
            }
            code = curl_easy_perform(curl);
            status = 0;
            curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);
            if (code == CURLE_OK && status >= 200 && status < 300) break;
            if (!is_local_call || (code != CURLE_COULDNT_CONNECT && status != 503)) break;
        }
        curl_slist_free_all(headers);
        curl_easy_cleanup(curl);
        stream_state.flush_tail();
        metrics.total_ms = std::chrono::duration<double, std::milli>(
            std::chrono::steady_clock::now() - t_start).count();

        if (code != CURLE_OK || status < 200 || status >= 300) {
            if (tts_started) sentence_pub_->publish(String().set__data("__STREAM_END__:" + turn));
            RCLCPP_WARN(get_logger(), "LLM request failed code=%d http=%ld", code, status);
            if (metrics_out) *metrics_out = metrics;
            return {};
        }

        std::string final_text;
        if (stream_state.saw_sse) {
            final_text = !stream_state.full_text.empty() ? stream_state.full_text : stream_state.reasoning_text;
            if (stream_tts && tts_started) {
                if (!trim(sent_buf).empty()) flush_sentence(sent_buf);
                sentence_pub_->publish(String().set__data("__STREAM_END__:" + turn));
                metrics.streamed_tts = true;
            } else if (stream_tts && !final_text.empty()) {
                for (const auto& part : sentences(final_text)) flush_sentence(part);
                if (tts_started) {
                    sentence_pub_->publish(String().set__data("__STREAM_END__:" + turn));
                    metrics.streamed_tts = true;
                }
            }
            if (!final_text.empty()) {
                publish_stream_delta(generation, "", final_text, true, target_label, metrics);
            }
        } else {
            // Graceful fallback for non-SSE JSON endpoints (including mock test servers).
            Json::CharReaderBuilder builder;
            Json::Value parsed;
            std::string errors;
            std::istringstream input(stream_state.raw_buffer);
            if (!Json::parseFromStream(builder, input, &parsed, &errors)) {
                if (metrics_out) *metrics_out = metrics;
                return {};
            }
            const auto content = parsed["choices"][0]["message"]["content"].asString();
            final_text = !content.empty() ? content : parsed["choices"][0]["message"].get("reasoning_content", "").asString();
            if (!final_text.empty()) {
                metrics.ttft_ms = metrics.total_ms;
                publish_stream_delta(generation, final_text, final_text, true, target_label, metrics);
            }
        }
        if (metrics_out) *metrics_out = metrics;
        return final_text;
    }

    static int chinese_number(const std::string& token) {
        int total = 0;
        int current = 0;
        bool any = false;
        for (size_t index = 0; index + 3 <= token.size(); index += 3) {
            const auto glyph = token.substr(index, 3);
            int digit = -1;
            if (glyph == "一") digit = 1;
            else if (glyph == "二" || glyph == "两") digit = 2;
            else if (glyph == "三") digit = 3;
            else if (glyph == "四") digit = 4;
            else if (glyph == "五") digit = 5;
            else if (glyph == "六") digit = 6;
            else if (glyph == "七") digit = 7;
            else if (glyph == "八") digit = 8;
            else if (glyph == "九") digit = 9;
            else if (glyph == "零" || glyph == "〇") {
                any = true;
                continue;
            } else if (glyph == "十") {
                total += (current == 0 ? 1 : current) * 10;
                current = 0;
                any = true;
                continue;
            } else if (glyph == "百") {
                total += (current == 0 ? 1 : current) * 100;
                current = 0;
                any = true;
                continue;
            } else {
                return -1;
            }
            current = current * 10 + digit;
            any = true;
        }
        if (!any || token.size() % 3 != 0) return -1;
        return total + current;
    }

    static double chinese_decimal(const std::string& token) {
        const auto dot = token.find("点");
        if (dot == std::string::npos) {
            const int whole = chinese_number(token);
            return whole < 0 ? -1.0 : static_cast<double>(whole);
        }
        const int whole = dot == 0 ? 0 : chinese_number(token.substr(0, dot));
        if (whole < 0) return -1.0;
        double value = whole;
        double scale = 0.1;
        for (size_t index = dot + std::string("点").size(); index + 3 <= token.size(); index += 3) {
            const auto glyph = token.substr(index, 3);
            int digit = glyph == "一" ? 1 : glyph == "二" || glyph == "两" ? 2 : glyph == "三" ? 3 :
                        glyph == "四" ? 4 : glyph == "五" ? 5 : glyph == "六" ? 6 : glyph == "七" ? 7 :
                        glyph == "八" ? 8 : glyph == "九" ? 9 : glyph == "零" || glyph == "〇" ? 0 : -1;
            if (digit < 0) return -1.0;
            value += digit * scale;
            scale *= 0.1;
        }
        return value;
    }

    static std::string repair_spoken_pressure(std::string text) {
        if (text.find("血压") == std::string::npos) return text;
        auto replace_all = [&text](const std::string& from, const std::string& to) {
            for (size_t pos = 0; (pos = text.find(from, pos)) != std::string::npos; pos += to.size()) {
                text.replace(pos, from.size(), to);
            }
        };
        if (text.size() >= std::string("比时").size() &&
            text.compare(text.size() - std::string("比时").size(), std::string("比时").size(), "比时") == 0) {
            text.replace(text.size() - std::string("比时").size(), std::string("比时").size(), "比九十");
        }
        replace_all("比较时", "比九十");
        replace_all("是比", "十比");
        replace_all("比就时", "比九十");
        return text;
    }

    bool record_vital(const std::string& raw, uint64_t generation, std::string* speech_out = nullptr) {
        if (raw.find("记录") == std::string::npos && raw.find("记一下") == std::string::npos) return false;
        std::string text = repair_spoken_pressure(raw);
        std::smatch match;
        Json::Value sample;
        std::string speech;
        int systolic = 0;
        int diastolic = 0;
        bool blood_pressure = false;
        if (std::regex_search(text, match, std::regex("血压[^0-9]{0,8}([0-9]{2,3})\\s*[~/／-]\\s*([0-9]{2,3})")) ||
            std::regex_search(text, match, std::regex("血压[^0-9]{0,12}([0-9]{2,3})[^0-9]{1,9}([0-9]{2,3})"))) {
            systolic = std::stoi(match[1].str());
            diastolic = std::stoi(match[2].str());
            blood_pressure = true;
        } else {
            const auto mark = text.find("血压");
            if (mark != std::string::npos) {
                const auto rest = text.substr(mark + std::string("血压").size());
                const std::string digits = "零〇一二两三四五六七八九十百";
                auto take = [&](size_t& cursor) {
                    const auto begin = cursor;
                    while (cursor + 3 <= rest.size() && digits.find(rest.substr(cursor, 3)) != std::string::npos) cursor += 3;
                    if (cursor == begin) return -1;
                    return chinese_number(rest.substr(begin, cursor - begin));
                };
                size_t cursor = 0;
                while (cursor < rest.size() && rest[cursor] != '/' && rest.compare(cursor, 3, "比") != 0 &&
                       digits.find(rest.substr(cursor, std::min<size_t>(3, rest.size() - cursor))) == std::string::npos) {
                    const auto byte = static_cast<unsigned char>(rest[cursor]);
                    cursor += byte < 0x80 ? 1 : ((byte & 0xE0) == 0xC0 ? 2 : 3);
                }
                const int high = take(cursor);
                if (cursor < rest.size() && (rest[cursor] == '/' || rest[cursor] == '-' || rest.compare(cursor, 3, "比") == 0)) {
                    cursor += rest.compare(cursor, 3, "比") == 0 ? 3 : 1;
                }
                const int low = take(cursor);
                if (high >= 60 && low >= 30) {
                    systolic = high;
                    diastolic = low;
                    blood_pressure = true;
                }
            }
        }
        if (blood_pressure) {
            sample["metric"] = "sbp";
            sample["value"] = systolic;
            sample["paired_dbp"] = diastolic;
            sample["device_id"] = "voice_fast_path";
            speech = "已记录血压 " + std::to_string(systolic) + "/" + std::to_string(diastolic) + "。";
            text = "记录血压" + std::to_string(systolic) + "/" + std::to_string(diastolic);
            vital_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), sample)));
            sample["metric"] = "dbp";
            sample["value"] = diastolic;
            sample.removeMember("paired_dbp");
            vital_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), sample)));
            record_profile_vital("bp", std::to_string(systolic) + "/" + std::to_string(diastolic));
        } else if (text.find("血压") != std::string::npos) {
            speech = "血压数字没听清，请再说一遍，例如一百四十比九十。";
        } else if (text.find("血糖") != std::string::npos || text.find("心率") != std::string::npos) {
            const bool glucose = text.find("血糖") != std::string::npos;
            const auto mark = text.find(glucose ? "血糖" : "心率");
            const auto rest = text.substr(mark + std::string(glucose ? "血糖" : "心率").size());
            double reading = -1;
            if (std::regex_search(rest, match, std::regex(glucose ? "^[^0-9]{0,6}([0-9]+(?:\\.[0-9]+)?)" : "^[^0-9]{0,6}([0-9]{2,3})"))) {
                reading = std::stod(match[1].str());
            } else {
                const std::string digits = "零〇一二两三四五六七八九十百点";
                size_t cursor = 0;
                while (cursor < rest.size() &&
                       digits.find(rest.substr(cursor, std::min<size_t>(3, rest.size() - cursor))) == std::string::npos) {
                    const auto byte = static_cast<unsigned char>(rest[cursor]);
                    cursor += byte < 0x80 ? 1 : ((byte & 0xE0) == 0xC0 ? 2 : 3);
                    if (cursor > 12) break;
                }
                const auto begin = cursor;
                while (cursor + 3 <= rest.size() && digits.find(rest.substr(cursor, 3)) != std::string::npos) cursor += 3;
                if (cursor > begin) reading = chinese_decimal(rest.substr(begin, cursor - begin));
            }
            if (reading < 0) return false;
            sample["metric"] = glucose ? "glucose" : "heart_rate";
            sample["value"] = reading;
            sample["device_id"] = "voice_fast_path";
            std::ostringstream spoken_value;
            spoken_value << std::setprecision(4) << reading;
            speech = std::string(glucose ? "已记录血糖 " : "已记录心率 ") + spoken_value.str() + "。";
            text = std::string(glucose ? "记录血糖" : "记录心率") + spoken_value.str();
            vital_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), sample)));
            record_profile_vital(glucose ? "glucose" : "heart_rate", spoken_value.str());
        } else {
            return false;
        }
        if (speech_out) {
            *speech_out = speech;
            return true;
        }
        med_agent_cpp::RouteDecision route;
        route.target = "local";
        route.reason = "体征记录由本地工具闭环";
        route.force_local = true;
        continuity_->begin_task(text, "vital_record", route);
        continuity_->complete(speech);
        publish_trace();
        publish_display_card("vital_record", "体征记录", speech, speech, false);
        publish_text(speech, generation);
        return true;
    }

    static std::string utf8_prefix(const std::string& text, size_t max_bytes) {
        if (text.size() <= max_bytes) return text;
        size_t end = max_bytes;
        while (end > 0 && (static_cast<unsigned char>(text[end]) & 0xC0) == 0x80) --end;
        return text.substr(0, end);
    }

    void close_fast(const std::string& text, const std::string& intent, const std::string& reason,
                    const std::string& speech, uint64_t generation) {
        med_agent_cpp::RouteDecision route;
        route.target = "local";
        route.reason = reason;
        route.force_local = true;
        continuity_->begin_task(text, intent, route);
        continuity_->complete(speech);
        publish_trace();
        const auto title = intent == "emergency" ? "紧急引导" : intent == "skin_check" ? "图像采集"
                           : intent == "device_check" ? "设备自检" : intent == "vital_record" ? "体征记录" : "本地工具";
        publish_display_card(intent, title, speech, speech, false);
        publish_text(speech, generation);
    }

    void stamp_display_scope(Json::Value& card) const {
        card["scene"] = continuity_->device_scene();
        card["targets"] = continuity_->display_targets();
    }

    void on_device_register(const std::string& raw) {
        Json::Value record;
        Json::CharReaderBuilder builder;
        std::string errors;
        std::istringstream input(raw);
        if (!Json::parseFromStream(builder, input, &record, &errors) || !record.isObject()) return;
        continuity_->register_associated_device(
            record.get("id", "").asString(), record.get("type", "display").asString(),
            record.get("scene", "").asString(), record.get("capabilities", Json::Value(Json::arrayValue)),
            get_parameter("associated_device_ttl_sec").as_double());
    }

    void on_device_heartbeat(const std::string& raw) {
        Json::Value record;
        Json::CharReaderBuilder builder;
        std::string errors;
        std::istringstream input(raw);
        if (!Json::parseFromStream(builder, input, &record, &errors) || !record.isObject()) return;
        continuity_->touch_associated_device(
            record.get("id", "").asString(), get_parameter("associated_device_ttl_sec").as_double());
    }

    void publish_display_card(const std::string& kind, const std::string& title, const std::string& speech,
                              const std::string& display, bool low_confidence) {
        Json::Value card;
        card["kind"] = kind;
        card["title"] = title;
        card["speech"] = speech;
        card["display"] = display;
        card["low_confidence"] = low_confidence;
        card["leaves_device"] = false;
        stamp_display_scope(card);
        display_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), card)));
    }

    void on_health_timeline(const std::string& raw) {
        Json::Value timeline;
        Json::CharReaderBuilder builder;
        std::string errors;
        std::istringstream input(raw);
        if (!Json::parseFromStream(builder, input, &timeline, &errors) || !timeline.isObject()) return;
        if (!timeline.isMember("context_packet") || !timeline["context_packet"].isObject()) return;
        Json::Value safe = timeline["context_packet"];
        safe.removeMember("data");
        std::lock_guard<std::mutex> lock(health_mutex_);
        health_packet_ = Json::writeString(Json::StreamWriterBuilder(), safe);
        health_packet_at_ = std::chrono::steady_clock::now();
    }

    void load_medication_rules() {
        med_rules_.clear();
        std::vector<fs::path> candidates;
        if (const char* ws = std::getenv("MED_AGENT_WS")) {
            candidates.push_back(fs::path(ws) / "src/med_agent/config/medication_safety_rules.json");
        }
        if (!package_share_.empty()) {
            candidates.push_back(fs::path(package_share_) / "config/medication_safety_rules.json");
        }
        candidates.push_back("/home/jetson/Desktop/med-agent_ws/src/med_agent/config/medication_safety_rules.json");
        for (const auto& path : candidates) {
            std::ifstream input(path);
            if (!input) continue;
            Json::CharReaderBuilder builder;
            std::string errors;
            if (Json::parseFromStream(builder, input, &med_rules_, &errors) && med_rules_["drugs"].isObject()) {
                return;
            }
            med_rules_.clear();
        }
    }

    bool mentions_known_drug(const std::string& text) const {
        if (!med_rules_["drugs"].isObject()) return false;
        const auto& rules = med_rules_;
        for (const auto& name : rules["drugs"].getMemberNames()) {
            if (text.find(name) != std::string::npos) return true;
            for (const auto& alias : rules["drugs"][name].get("aliases", Json::arrayValue)) {
                const auto label = alias.asString();
                if (!label.empty() && text.find(label) != std::string::npos) return true;
            }
        }
        return false;
    }

    void load_patient_profile() {
        patient_profile_ = Json::Value(Json::objectValue);
        patient_profile_["allergies"] = Json::Value(Json::arrayValue);
        patient_profile_["active_drugs"] = Json::Value(Json::arrayValue);
        patient_profile_["conditions"] = Json::Value(Json::arrayValue);
        patient_profile_["recent_vitals"] = Json::Value(Json::objectValue);
        patient_profile_["pregnant"] = false;
        patient_profile_["breastfeeding"] = false;
        patient_profile_["age"] = -1;
        std::ifstream in(profile_path_);
        if (!in) return;
        Json::Value parsed;
        Json::CharReaderBuilder rb;
        std::string err;
        if (Json::parseFromStream(rb, in, &parsed, &err) && parsed.isObject()) {
            patient_profile_ = parsed;
        }
    }

    void save_patient_profile() const {
        Json::StreamWriterBuilder wb;
        wb["emitUTF8"] = true;
        const std::string data = Json::writeString(wb, patient_profile_) + "\n";
        const auto tmp = profile_path_.string() + ".tmp";
#ifndef _WIN32
        const int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (fd < 0) return;
        const auto wrote = ::write(fd, data.data(), data.size());
        if (wrote == static_cast<ssize_t>(data.size())) {
            ::fsync(fd);
            ::close(fd);
            std::error_code ec;
            fs::rename(tmp, profile_path_, ec);
        } else {
            ::close(fd);
            std::error_code ec;
            fs::remove(tmp, ec);
        }
#else
        std::ofstream out(tmp, std::ios::trunc);
        if (!out) return;
        out << data;
        out.flush();
        out.close();
        std::error_code ec;
        fs::rename(tmp, profile_path_, ec);
#endif
    }

    static bool json_array_has(const Json::Value& arr, const std::string& val) {
        if (!arr.isArray()) return false;
        for (const auto& item : arr) {
            if (item.isString() && item.asString() == val) return true;
        }
        return false;
    }

    void record_profile_vital(const std::string& key, const std::string& val) {
        std::lock_guard<std::mutex> lk(profile_mutex_);
        patient_profile_["recent_vitals"][key] = val;
        save_patient_profile();
    }

    void update_patient_profile_from_utterance(const std::string& text) {
        // Only persist explicit first-person clinical facts to local-only patient_profile.json.
        const bool first_person = contains_any(text, {"我", "本人", "平时", "目前", "既往", "正在"});
        if (!first_person) return;
        std::lock_guard<std::mutex> lk(profile_mutex_);
        bool changed = false;
        if (contains_any(text, {"怀孕", "妊娠", "孕期"}) && !patient_profile_.get("pregnant", false).asBool()) {
            patient_profile_["pregnant"] = true;
            changed = true;
        }
        if (contains_any(text, {"哺乳", "喂奶"}) && !patient_profile_.get("breastfeeding", false).asBool()) {
            patient_profile_["breastfeeding"] = true;
            changed = true;
        }
        if (contains_any(text, {"我今年", "我年龄", "本人"}) && text.find("岁") != std::string::npos) {
            std::smatch m;
            if (std::regex_search(text, m, std::regex("([0-9]{1,3})\\s*岁"))) {
                patient_profile_["age"] = std::stoi(m[1].str());
                changed = true;
            }
        }
        if (med_rules_["drugs"].isObject()) {
            if (text.find("过敏") != std::string::npos) {
                for (const auto& name : med_rules_["drugs"].getMemberNames()) {
                    for (const auto& kw : med_rules_.get("allergy_keyword_map", Json::objectValue).get(name, Json::arrayValue)) {
                        const auto label = kw.asString();
                        if (!label.empty() && text.find(label) != std::string::npos &&
                            !json_array_has(patient_profile_["allergies"], label)) {
                            patient_profile_["allergies"].append(label);
                            changed = true;
                        }
                    }
                }
            }
            if (contains_any(text, {"在吃", "在服", "服用", "平时吃", "长期吃"})) {
                auto try_add_drug = [&](const std::string& label, const std::string& canonical) {
                    if (!label.empty() && text.find(label) != std::string::npos &&
                        !json_array_has(patient_profile_["active_drugs"], canonical)) {
                        patient_profile_["active_drugs"].append(canonical);
                        changed = true;
                    }
                };
                for (const auto& name : med_rules_["drugs"].getMemberNames()) {
                    try_add_drug(name, name);
                    for (const auto& alias : med_rules_["drugs"][name].get("aliases", Json::arrayValue)) {
                        try_add_drug(alias.asString(), name);
                    }
                    for (const auto& inter : med_rules_["drugs"][name].get("interactions", Json::arrayValue)) {
                        const auto other = inter.get("with_drug", "").asString();
                        if (!other.empty()) try_add_drug(other, other);
                    }
                }
            }
            if (contains_any(text, {"我有", "既往", "患有", "确诊", "病史"})) {
                for (const auto& name : med_rules_["drugs"].getMemberNames()) {
                    for (const auto& cond : med_rules_["drugs"][name].get("contraindicated_conditions", Json::arrayValue)) {
                        const auto label = cond.asString();
                        if (!label.empty() && text.find(label) != std::string::npos &&
                            !json_array_has(patient_profile_["conditions"], label)) {
                            patient_profile_["conditions"].append(label);
                            changed = true;
                        }
                    }
                }
            }
        }
        if (changed) save_patient_profile();
    }

    std::string profile_context_for_shield() const {
        std::lock_guard<std::mutex> lk(profile_mutex_);
        std::string extra;
        if (patient_profile_["allergies"].isArray() && !patient_profile_["allergies"].empty()) {
            extra += " 过敏史:";
            for (const auto& a : patient_profile_["allergies"]) extra += a.asString() + ",";
            extra += "过敏";
        }
        if (patient_profile_["active_drugs"].isArray() && !patient_profile_["active_drugs"].empty()) {
            extra += " 在服药物:";
            for (const auto& d : patient_profile_["active_drugs"]) extra += d.asString() + ",";
        }
        if (patient_profile_["conditions"].isArray() && !patient_profile_["conditions"].empty()) {
            extra += " 基础疾病:";
            for (const auto& c : patient_profile_["conditions"]) extra += c.asString() + ",";
        }
        if (patient_profile_.get("pregnant", false).asBool()) extra += " 妊娠期孕";
        if (patient_profile_.get("breastfeeding", false).asBool()) extra += " 哺乳期";
        const int age = patient_profile_.get("age", -1).asInt();
        if (age >= 0) extra += " " + std::to_string(age) + "岁";
        return extra;
    }

    std::string profile_human_summary() const {
        std::lock_guard<std::mutex> lk(profile_mutex_);
        std::vector<std::string> parts;
        auto join_arr = [](const Json::Value& arr) {
            std::string s;
            for (const auto& item : arr) {
                if (!s.empty()) s += "、";
                s += item.asString();
            }
            return s;
        };
        if (patient_profile_["allergies"].isArray() && !patient_profile_["allergies"].empty())
            parts.push_back("过敏史：" + join_arr(patient_profile_["allergies"]));
        if (patient_profile_["active_drugs"].isArray() && !patient_profile_["active_drugs"].empty())
            parts.push_back("在服药物：" + join_arr(patient_profile_["active_drugs"]));
        if (patient_profile_["conditions"].isArray() && !patient_profile_["conditions"].empty())
            parts.push_back("基础疾病：" + join_arr(patient_profile_["conditions"]));
        if (patient_profile_.get("pregnant", false).asBool()) parts.push_back("状态：妊娠期");
        if (patient_profile_.get("breastfeeding", false).asBool()) parts.push_back("状态：哺乳期");
        if (patient_profile_.get("age", -1).asInt() >= 0)
            parts.push_back("年龄：" + std::to_string(patient_profile_["age"].asInt()) + "岁");
        if (patient_profile_["recent_vitals"].isObject() && !patient_profile_["recent_vitals"].empty()) {
            std::string vs;
            for (const auto& k : patient_profile_["recent_vitals"].getMemberNames()) {
                if (!vs.empty()) vs += "，";
                vs += k + "=" + patient_profile_["recent_vitals"][k].asString();
            }
            parts.push_back("近期体征：" + vs);
        }
        if (parts.empty()) return "本地健康档案暂未记录过敏史、在服药物或基础疾病。";
        std::string out = "您的端侧健康档案（仅存本机）：";
        for (size_t i = 0; i < parts.size(); ++i) {
            if (i > 0) out += "；";
            out += parts[i];
        }
        return out + "。";
    }

    std::string list_saved_reminders() const {
        std::ifstream in(reminder_path_);
        if (!in) return "当前还没有设置任何本地提醒。";
        std::vector<std::string> items;
        std::string line;
        while (std::getline(in, line)) {
            if (line.empty()) continue;
            Json::Value ev; Json::CharReaderBuilder rb; std::string err; std::istringstream ss(line);
            if (!Json::parseFromStream(rb, ss, &ev, &err) || !ev["task"].isObject()) continue;
            const auto& t = ev["task"];
            items.push_back(t.get("time", "").asString() + " " + t.get("description", "").asString());
        }
        if (items.empty()) return "当前还没有设置任何本地提醒。";
        const size_t start = items.size() > 5 ? items.size() - 5 : 0;
        std::string out = "已设置的本地提醒共 " + std::to_string(items.size()) + " 条，最近几条：";
        for (size_t i = start; i < items.size(); ++i) {
            if (i > start) out += "；";
            out += items[i];
        }
        return out + "。";
    }

    std::string medication_block_reason(const std::string& raw_text) const {
        if (!med_rules_["drugs"].isObject()) return {};
        const auto& rules = med_rules_;
        // Merge current utterance with persistent local-only patient profile so cross-turn
        // allergies, active medications, and chronic conditions are always enforced by the shield.
        const std::string profile_extra = profile_context_for_shield();
        const std::string text = profile_extra.empty() ? raw_text : (raw_text + profile_extra);
        const bool pregnant = text.find("孕") != std::string::npos;
        const bool breastfeeding = text.find("哺乳") != std::string::npos;
        std::smatch match;
        int age = -1;
        if (std::regex_search(text, match, std::regex("([0-9]{1,3})\\s*岁"))) {
            age = std::stoi(match[1].str());
        } else {
            const auto years = text.rfind("岁");
            if (years != std::string::npos && years >= 3) {
                auto begin = years;
                while (begin >= 3) {
                    const auto glyph = text.substr(begin - 3, 3);
                    const bool numeral = glyph == "一" || glyph == "二" || glyph == "两" || glyph == "三" ||
                                         glyph == "四" || glyph == "五" || glyph == "六" || glyph == "七" ||
                                         glyph == "八" || glyph == "九" || glyph == "十" || glyph == "零" || glyph == "〇";
                    if (!numeral) break;
                    begin -= 3;
                }
                if (begin < years) age = chinese_number(text.substr(begin, years - begin));
            }
        }
        int dose = std::regex_search(text, match, std::regex("([0-9]+)\\s*(?:mg|毫克)"))
                       ? std::stoi(match[1].str()) : 0;
        if (dose == 0) {
            const auto unit = text.find("毫克");
            const std::string numerals = "零〇一二两三四五六七八九十百";
            if (unit != std::string::npos && unit >= 3) {
                auto begin = unit;
                while (begin >= 3 && numerals.find(text.substr(begin - 3, 3)) != std::string::npos) begin -= 3;
                if (begin < unit) {
                    const int spoken = chinese_number(text.substr(begin, unit - begin));
                    if (spoken > 0) dose = spoken;
                }
            }
        }
        int times_per_day = 1;
        const std::pair<const char*, int> counts[] = {
            {"一", 1}, {"二", 2}, {"三", 3}, {"四", 4}, {"五", 5}, {"六", 6}};
        for (const char* marker : {"一天", "每日"}) {
            for (const auto& item : counts) {
                if (text.find(std::string(marker) + item.first + "次") != std::string::npos) {
                    times_per_day = item.second;
                }
            }
        }
        if (times_per_day == 1 &&
            std::regex_search(text, match, std::regex("(?:一天|每日)[^0-9]{0,2}([0-9]+)\\s*次"))) {
            times_per_day = std::max(1, std::stoi(match[1].str()));
        }
        const auto mentioned = [&](const std::string& name, const Json::Value& drug) {
            if (text.find(name) != std::string::npos) return true;
            for (const auto& alias : drug.get("aliases", Json::arrayValue)) {
                const auto label = alias.asString();
                if (!label.empty() && text.find(label) != std::string::npos) return true;
            }
            return false;
        };
        std::vector<std::string> reasons;
        for (const auto& name : rules["drugs"].getMemberNames()) {
            const auto& drug = rules["drugs"][name];
            if (!mentioned(name, drug)) continue;
            const int limit = drug.get("max_single_dose_mg", 0).asInt();
            const int daily = drug.get("max_daily_dose_mg", 0).asInt();
            if (dose > 0 && limit > 0 && dose > limit) {
                reasons.push_back(name + "单次" + std::to_string(dose) + "mg超过上限" + std::to_string(limit) + "mg");
            }
            if (dose > 0 && daily > 0 && dose * times_per_day > daily) {
                reasons.push_back(name + "每日" + std::to_string(dose * times_per_day) + "mg超过上限" +
                                  std::to_string(daily) + "mg");
            }
            if (text.find("过敏") != std::string::npos) {
                for (const auto& keyword : rules.get("allergy_keyword_map", Json::objectValue).get(name, Json::arrayValue)) {
                    const auto label = keyword.asString();
                    if (!label.empty() && text.find(label) != std::string::npos) {
                        reasons.push_back(name + "与已提及的过敏史冲突");
                        break;
                    }
                }
            }
            if (pregnant) {
                if (!drug.isMember("contraindicated_pregnant")) reasons.push_back(name + "缺少妊娠期规则，需要人工复核");
                else if (drug["contraindicated_pregnant"].asBool()) reasons.push_back(name + "对妊娠期属于禁忌");
            }
            if (breastfeeding) {
                if (!drug.isMember("contraindicated_breastfeeding")) reasons.push_back(name + "缺少哺乳期规则，需要人工复核");
                else if (drug["contraindicated_breastfeeding"].asBool()) reasons.push_back(name + "对哺乳期属于禁忌");
            }
            if (age >= 0) {
                if (drug.isMember("min_age") && age < drug["min_age"].asInt()) {
                    reasons.push_back(name + "患者年龄" + std::to_string(age) + "岁，低于规则允许的" +
                                      std::to_string(drug["min_age"].asInt()) + "岁");
                }
                if (drug.isMember("max_age") && age > drug["max_age"].asInt()) {
                    reasons.push_back(name + "患者年龄" + std::to_string(age) + "岁，高于规则允许的" +
                                      std::to_string(drug["max_age"].asInt()) + "岁");
                }
            }
            for (const auto& condition : drug.get("contraindicated_conditions", Json::arrayValue)) {
                const auto label = condition.asString();
                if (label.empty()) continue;
                bool hit = text.find(label) != std::string::npos;
                if (!hit) {
                    for (const char* phrase : {"肝功能不全", "肝功能异常", "活动性肝病", "转氨酶升高",
                                               "肾功能不全", "肾功能异常"}) {
                        if (text.find(phrase) != std::string::npos && label.find(phrase) != std::string::npos) {
                            hit = true;
                            break;
                        }
                    }
                }
                if (hit) reasons.push_back(name + "与已提及的" + label + "存在禁忌");
            }
            for (const auto& interaction : drug.get("interactions", Json::arrayValue)) {
                const auto other = interaction.get("with_drug", "").asString();
                const bool named = !other.empty() &&
                    (rules["drugs"].isMember(other) ? mentioned(other, rules["drugs"][other])
                                                    : text.find(other) != std::string::npos);
                const bool other_mentioned = named ||
                    (other == "酒精" && (text.find("喝酒") != std::string::npos || text.find("饮酒") != std::string::npos)) ||
                    (other == "含碘造影剂" && text.find("造影") != std::string::npos);
                if (other_mentioned) {
                    reasons.push_back(name + "与" + other + "有相互作用：" + interaction.get("risk", "").asString());
                }
            }
        }
        for (const auto& name : rules["drugs"].getMemberNames()) {
            if (!mentioned(name, rules["drugs"][name])) continue;
            const auto category = rules["drugs"][name].get("category", "").asString();
            if (category.empty()) continue;
            for (const auto& other : rules["drugs"].getMemberNames()) {
                if (other <= name || !mentioned(other, rules["drugs"][other])) continue;
                if (rules["drugs"][other].get("category", "").asString() != category) continue;
                std::string risk = "同类药物重复使用，副作用叠加";
                for (const auto& group : rules.get("category_duplicate_groups", Json::arrayValue)) {
                    if (group.get("category", "").asString() == category) risk = group.get("risk", risk).asString();
                }
                reasons.push_back(name + "与" + other + "同类（" + category + "）：" + risk);
            }
        }
        std::string joined;
        for (const auto& reason : reasons) {
            if (!joined.empty()) joined += "；";
            joined += reason;
        }
        return joined;
    }

    void process(const std::string& text, bool interrupted, const std::string& session = {},
                 bool woke_from_idle = false) {
        std::unique_lock<std::mutex> process_lock(process_mutex_);
        const auto take_turn = [this]() { return generation_.fetch_add(1) + 1; };
        if (!session.empty()) continuity_->set_session(session);
        active_input_ = text;
        publish_status(interrupted ? "interrupted" : "thinking");
        if (hitl_reminder_confirm_ && handle_hitl_voice(text, take_turn)) return;
        if (med_agent_cpp::is_local_emergency(text)) {
            const auto generation = take_turn();
            close_fast(text, "emergency", "紧急引导由本地工具闭环",
                       "这可能是需要立即处理的急症。请马上拨打120，并让身边的人陪同，不要自行驾车。", generation);
            return;
        }
        // Slot-filling continuation: if a previous turn asked for a missing reminder time,
        // merge the user's time reply with the pending description and proceed.
        std::string working_text = text;
        {
            const auto now = std::chrono::steady_clock::now();
            if (pending_slot_.active && now < pending_slot_.deadline &&
                contains_any(text, {"点", "时", ":", "：", "早上", "晚上", "中午"})) {
                working_text = pending_slot_.description + " " + text;
                pending_slot_.active = false;
            } else if (pending_slot_.active && now >= pending_slot_.deadline) {
                pending_slot_.active = false;
            }
        }
        // Fast-loop inspection/management of local-only patient profile and reminders.
        if (contains_any(working_text, {"清空健康档案", "清除健康档案"})) {
            const auto generation = take_turn();
            {
                std::lock_guard<std::mutex> lk(profile_mutex_);
                std::error_code ec;
                fs::remove(profile_path_, ec);
                load_patient_profile();
            }
            close_fast(working_text, "profile_manage", "本地健康档案工具闭环", "已清空本地健康档案。", generation);
            return;
        }
        if (contains_any(working_text, {"查看健康档案", "我的健康档案", "查看我的档案"})) {
            const auto generation = take_turn();
            close_fast(working_text, "profile_query", "本地健康档案工具闭环", profile_human_summary(), generation);
            return;
        }
        if (contains_any(working_text, {"查看提醒", "我的提醒", "有哪些提醒"})) {
            const auto generation = take_turn();
            close_fast(working_text, "reminder_list", "本地提醒工具闭环", list_saved_reminders(), generation);
            return;
        }
        const bool skin_capture = contains_any(working_text, {"拍照", "看皮肤", "皮肤检查", "皮疹", "红疹"}) ||
                                  (working_text.find("皮肤") != std::string::npos && contains_any(working_text, {"看", "拍", "检查"}));
        if (skin_capture) {
            const auto generation = take_turn();
            capture_pub_->publish(String().set__data(working_text));
            close_fast(working_text, "skin_check", "图像采集由本地工具闭环",
                       "我准备拍摄，请确认画面中只有需要检查的皮肤区域，并保持光线充足。", generation);
            return;
        }
        const bool has_vital_intent = (working_text.find("记录") != std::string::npos || working_text.find("记一下") != std::string::npos) &&
                                      contains_any(working_text, {"血压", "血糖", "心率"});
        const bool has_reminder_word = contains_any(working_text, {"提醒", "闹钟"});
        const bool has_reminder_time = contains_any(working_text, {"点", "时", ":", "：", "早上", "晚上", "中午"});
        // Multi-step compound planner: execute BOTH vital recording AND reminder scheduling when combined in one utterance.
        if (has_vital_intent && has_reminder_word && has_reminder_time) {
            const auto generation = take_turn();
            std::string vital_speech;
            const bool vital_ok = record_vital(working_text, generation, &vital_speech);
            int hour = -1, minute = 0;
            const bool time_ok = parse_reminder_time(working_text, hour, minute);
            if (vital_ok && time_ok) {
                med_agent_cpp::RouteDecision route;
                route.target = "local";
                route.reason = "多步复合本地工具闭环（体征+提醒）";
                route.force_local = true;
                continuity_->begin_task(working_text, "compound_local", route);
                const auto blocked = medication_block_reason(working_text);
                std::string combined;
                if (!blocked.empty()) {
                    std::ofstream audit(runtime_root_ / "medication_reminder_audit.jsonl", std::ios::app);
                    Json::Value row;
                    row["audit_id"] = "aud-voice-" + std::to_string(generation);
                    row["summary"] = working_text;
                    row["decision"] = "blocked";
                    row["blocked"] = true;
                    row["reason"] = blocked;
                    Json::StreamWriterBuilder builder;
                    builder["indentation"] = "";
                    audit << Json::writeString(builder, row) << "\n";
                    audit.flush();
                    combined = vital_speech + "但用药提醒被安全护盾拦截：" + blocked + "。请遵医嘱。";
                } else {
                    std::ostringstream tss;
                    tss << std::setw(2) << std::setfill('0') << hour << ":" << std::setw(2) << minute;
                    Json::Value task;
                    task["id"] = "rem-cpp-" + std::to_string(generation);
                    task["description"] = working_text;
                    task["time"] = tss.str();
                    task["created"] = std::to_string(std::time(nullptr));
                    task["medication"] = contains_any(working_text, {"药", "服用", "胶囊"}) || mentions_known_drug(working_text);
                    Json::Value event;
                    event["op"] = "schedule";
                    event["task"] = task;
                    Json::StreamWriterBuilder compact;
                    compact["indentation"] = "";
                    compact["emitUTF8"] = true;
                    std::ofstream journal(reminder_path_, std::ios::app);
                    journal << Json::writeString(compact, event) << "\n";
                    journal.flush();
                    Json::Value card;
                    card["kind"] = "reminder";
                    card["title"] = task.get("medication", false).asBool() ? "用药提醒" : "定时提醒";
                    card["time"] = tss.str();
                    card["description"] = working_text;
                    card["leaves_device"] = false;
                    reminder_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), card)));
                    combined = vital_speech + "同时已设置每天 " + tss.str() + " 的提醒。";
                }
                continuity_->complete(combined);
                publish_trace();
                publish_display_card("compound_local", "多步任务完成", combined, combined, false);
                publish_text(combined, generation);
                return;
            }
        }
        if ((working_text.find("记录") != std::string::npos || working_text.find("记一下") != std::string::npos) &&
            record_vital(working_text, take_turn())) return;
        if (contains_any(working_text, {"设备自检", "查看设备"})) {
            const auto generation = take_turn();
            const auto trace = continuity_->trace();
            const auto device = trace.get("device", Json::objectValue);
            const auto speech = "设备" + device.get("id", "未知").asString() + "，类型"
                                + device.get("type", "未知").asString() + "，场景"
                                + device.get("scene", "未知").asString() + "。";
            close_fast(working_text, "device_check", "设备自检由本地工具闭环", speech, generation);
            return;
        }
        // Slot-filling prompt when user asks to set a reminder without specifying a time.
        if (has_reminder_word && !has_reminder_time &&
            contains_any(working_text, {"提醒我", "设个提醒", "设置提醒", "定个闹钟"})) {
            const auto generation = take_turn();
            pending_slot_.active = true;
            pending_slot_.description = working_text;
            pending_slot_.deadline = std::chrono::steady_clock::now() + std::chrono::seconds(60);
            close_fast(working_text, "reminder_clarify", "缺少时间槽位，主动追问补全",
                       "好的，请问需要几点提醒您？例如晚上八点。", generation);
            return;
        }
        if (has_reminder_word && has_reminder_time) {
            const auto generation = take_turn();
            const auto intent = med_agent_cpp::classify_intent(working_text);
            const auto route = med_agent_cpp::decide_route(working_text, intent, 1, "good", false);
            continuity_->begin_task(working_text, intent, route);
            int hour = -1, minute = 0;
            if (parse_reminder_time(working_text, hour, minute)) {
                Json::Value task;
                task["id"] = "rem-cpp-" + std::to_string(generation);
                task["description"] = working_text;
                std::ostringstream time;
                time << std::setw(2) << std::setfill('0') << hour << ":" << std::setw(2) << minute;
                task["time"] = time.str();
                task["created"] = std::to_string(std::time(nullptr));
                task["medication"] = contains_any(working_text, {"药", "服用", "胶囊"}) || mentions_known_drug(working_text);
                const auto blocked = medication_block_reason(working_text);
                if (!blocked.empty()) {
                    std::ofstream audit(runtime_root_ / "medication_reminder_audit.jsonl", std::ios::app);
                    Json::Value row;
                    row["audit_id"] = "aud-voice-" + std::to_string(generation);
                    row["summary"] = working_text;
                    row["decision"] = "blocked";
                    row["text"] = working_text;
                    row["blocked"] = true;
                    row["reason"] = blocked;
                    Json::StreamWriterBuilder builder;
                    builder["indentation"] = "";
                    audit << Json::writeString(builder, row) << "\n";
                    audit.flush();
                    const auto speech = "这条用药提醒被安全护盾拦住了，不会写入。" + blocked + "。请按说明书剂量并咨询医生。";
                    continuity_->complete(speech);
                    publish_trace();
                    publish_text(speech, generation);
                    return;
                }
                if (hitl_reminder_confirm_) {
                    request_reminder_approval(task, time.str(), working_text, generation);
                    return;
                }
                schedule_reminder(task, time.str(), working_text, generation);
                return;
            }
        }
        // Persist explicit first-person clinical facts (allergies, active drugs, chronic conditions) locally.
        update_patient_profile_from_utterance(working_text);

        const auto intent = med_agent_cpp::classify_intent(text);
        const auto network = effective_network_quality();
        const bool has_media = text.find("data:image") != std::string::npos || text.find("/tmp/") != std::string::npos ||
                               text.find(";base64,") != std::string::npos || text.find("file://") != std::string::npos;
        const int planned_actions = intent == "health_report" ? 2 : 1;
        auto route = med_agent_cpp::decide_route(text, intent, planned_actions, network, has_media);
        const bool cloud_first_eligible = route.privacy != "critical" && route.allow_cloud &&
            intent != "reminder_set" && intent != "emergency" && intent != "skin_check" &&
            intent != "vital_record" && intent != "device_check";
        const bool interface_wake = cloud_first_eligible && interface_wake_pending_.exchange(false);
        if ((woke_from_idle || interface_wake) && cloud_first_eligible) {
            route.target = "cloud";
            route.reason = "深度待机后云端优先，本地大脑按需加载";
            route.require_sanitize = true;
            route.force_local = false;
        }
        const auto task_id = continuity_->begin_task(text, intent, route);
        if (task_id.empty()) {
            publish_text("上一个云端任务还在租约内，这一句先不另开执行。", generation_.load());
            return;
        }
        const auto generation = take_turn();
        if (continuity_->trace().get("lease_rejected", "").asString() == "cloud_cannot_preempt_edge") {
            route.target = "local";
            route.reason = "端侧租约仍有效，云端不能抢占";
            route.require_sanitize = false;
            route.force_local = true;
        }
        auto model_text = text;
        std::string cloud_text = text;
        if (route.require_sanitize) {
            const auto sanitized = med_agent_cpp::sanitize_for_cloud(text);
            cloud_text = sanitized.text;
            if (!sanitized.mappings.empty()) continuity_->remember_placeholders(sanitized.mappings);
        }
        std::string resume;
        if (route.target == "cloud" && get_parameter("demonstrate_handoff_break").as_bool()) {
            const auto before = continuity_->trace();
            Json::Value stale;
            stale["task_id"] = task_id;
            stale["projection_id"] = before["projection"].get("id", "").asString();
            stale["continuation"] = "迟到的旧回包";
            stale["continuation_hash"] = "0000000000000000";
            stale["vector"]["edge"] = 1;
            stale["vector"]["cloud"] = 9;
            continuity_->reject_or_accept(stale);
            continuity_->compensate("云端租约内没有返回");
            stale["continuation_hash"] = med_agent_cpp::sha256_prefix16("迟到的旧回包");
            continuity_->reject_or_accept(stale);
            resume = continuity_->resume_suffix();
            route.target = "local";
        }

        Json::Value sources;
        const bool rag_skipped = should_skip_rag(model_text);
        const auto lexical_context = rag_skipped ? std::string() : retrieve(model_text, sources);
        const auto graph = rag_skipped ? std::string() : graph_context(model_text, sources);
        auto context = lexical_context + graph;
        const bool health_query = contains_any(text, {"健康", "症状", "血压", "血糖", "心率", "体征", "皮肤", "病情"});
        if (health_query) {
            std::lock_guard<std::mutex> lock(health_mutex_);
            const auto age = std::chrono::duration<double>(std::chrono::steady_clock::now() - health_packet_at_).count();
            if (!health_packet_.empty() && age <= 900.0) {
                context += "\n[近期多模态健康事件]\n" + health_packet_;
            }
        }
        if (!resume.empty()) context += "\n" + resume;
        if (!sources.empty()) {
            sources_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), sources)));
        }
        continuity_->set_phase(route.target == "cloud" ? "handoff" : "inferring");
        publish_trace();
        process_lock.unlock();
        const auto forced = get_parameter("debug_local_answer").as_string();
        bool cloud_unavailable = false;
        bool cloud_adopted = false;
        bool generation_logged = false;
        CompleteMetrics last_metrics;
        std::string answer;
        if (route.target == "cloud" && forced.empty()) {
            const auto cloud_context = med_agent_cpp::sanitize_for_cloud(context).text;
            const auto cloud_answer = complete(cloud_text, cloud_context, generation, true, stream_enabled_, &last_metrics);
            if (continuity_->trace().get("task_id", "").asString() != task_id) return;
            const auto traced = continuity_->trace();
            Json::Value delta;
            delta["task_id"] = task_id;
            delta["projection_id"] = traced["projection"].get("id", "").asString();
            delta["continuation"] = cloud_answer;
            delta["continuation_hash"] = med_agent_cpp::sha256_prefix16(
                traced.get("partial", "").asString() + cloud_answer);
            delta["vector"] = traced["vector"];
            delta["vector"]["cloud"] = traced["vector"].get("cloud", 0).asInt() + 1;
            if (cloud_answer.empty()) {
                continuity_->compensate("云端不可用");
                cloud_unavailable = true;
                context += "\n" + continuity_->resume_suffix();
                route.target = "local";
                route.reason = "云端不可用，补偿回端侧检查点";
            } else if (!continuity_->cloud_lease_active()) {
                continuity_->compensate("云端租约内没有返回");
                continuity_->reject_or_accept(delta);
                cloud_unavailable = true;
                context += "\n" + continuity_->resume_suffix();
                route.target = "local";
                route.reason = "云端租约超时，补偿回端侧并拒绝迟到回包";
            } else {
                const auto merged = continuity_->reject_or_accept(delta);
                if (merged.get("merged", false).asBool()) {
                    answer = continuity_->restore_placeholders(merged.get("partial", cloud_answer).asString());
                    cloud_adopted = true;
                    generation_logged = true;
                    continuity_->note("routed_cloud_answer", "cloud");
                } else {
                    continuity_->compensate("云端续写未通过检查");
                    cloud_unavailable = true;
                    context += "\n" + continuity_->resume_suffix();
                    route.target = "local";
                    route.reason = "云端续写被拒绝，补偿回端侧检查点";
                }
            }
        }
        double pre_best_score = 0.0;
        for (const auto& source : sources) {
            pre_best_score = std::max(pre_best_score, source.get("score", 0.0).asDouble());
        }
        if (!cloud_adopted) {
            if (last_metrics.streamed_tts) {
                sentence_pub_->publish(String().set__data("__STREAM_STOP__:" + std::to_string(generation)));
                last_metrics.streamed_tts = false;
            }
            // Stream directly to TTS on local-only paths OR optimistically when RAG retrieval confidence is high
            // (if post-check cascade later escalates, __STREAM_STOP__ cuts audio in <20ms).
            const bool high_retrieval_conf = !sources.empty() && pre_best_score >= 3.0;
            const bool local_direct_tts = stream_enabled_ && forced.empty() &&
                (!cascade_enabled_ || route.privacy == "critical" || !route.allow_cloud || cloud_unavailable || high_retrieval_conf);
            answer = forced.empty() ? complete(model_text, context, generation, false, local_direct_tts, &last_metrics) : forced;
        }
        process_lock.lock();
        const bool still_current = continuity_->trace().get("task_id", "").asString() == task_id;
        if (!still_current) {
            continuity_->complete(answer, task_id);
            return;
        }
        bool model_failed = false;
        if (answer.empty()) {
            model_failed = true;
            answer = context.empty() ? "我暂时无法连接可用的模型服务。你可以稍后重试，或补充更具体的问题。"
                                     : "我找到了相关资料，但模型暂时无法生成回答。请稍后重试。";
        }
        double best_score = 0.0;
        for (const auto& source : sources) {
            best_score = std::max(best_score, source.get("score", 0.0).asDouble());
        }
        const double confidence = sources.empty() ? 0.4 : (best_score < 3.0 ? 0.45 : 0.9);
        const auto gate = med_agent_cpp::assess_cascade(
            answer, confidence, context,
            get_parameter("cascade_confidence_min").as_double(),
            get_parameter("cascade_support_min").as_double());
        const bool lease_kept = route.reason == "端侧租约仍有效，云端不能抢占";
        const bool escalate = cascade_enabled_ && !lease_kept && !cloud_unavailable && !cloud_adopted && !gate.passed &&
                              route.privacy != "critical" && route.allow_cloud;
        if (escalate) {
            if (last_metrics.streamed_tts) {
                sentence_pub_->publish(String().set__data("__STREAM_STOP__:" + std::to_string(generation)));
                last_metrics.streamed_tts = false;
            }
            const auto cloud_query = cloud_text;
            const auto cloud_answer = complete(cloud_query, context, generation, true, stream_enabled_, &last_metrics);
            if (!cloud_answer.empty()) {
                answer = continuity_->restore_placeholders(cloud_answer);
                model_failed = false;
                cloud_adopted = true;
                continuity_->note("cascade_cloud_answer", "cloud");
            } else {
                continuity_->note("cascade_escalate", gate.reason);
            }
        } else {
            continuity_->note(gate.passed ? "cascade_accept" : "cascade_keep_local", gate.reason);
        }
        if (!generation_logged) continuity_->append_generation(answer, cloud_adopted);
        continuity_->complete(answer, task_id);
        if (model_failed) continuity_->set_phase("failed");
        publish_trace();
        std::string spoken = answer;
        std::string display = answer;
        bool tts_already_streamed = last_metrics.streamed_tts;
        if (!gate.passed && !cloud_adopted) {
            // Low-confidence / compliance gate shortens spoken output and adds safety guardrail when offline.
            tts_already_streamed = false;
            if (gate.reason == "compliance" || med_agent_cpp::direct_medication_directive(answer)) {
                display = "【安全提示】请勿自行停药、换药或调整剂量，以下内容仅供参考，请遵医嘱。\n" + display;
                spoken = "请勿自行调整用药或轻信绝对化结论，具体方案请咨询主治医生。仅供参考，不能替代就医。";
            } else {
                spoken = answer.size() > 48 ? utf8_prefix(answer, 48) : answer;
                spoken += "。仅供参考，不能替代就医。";
            }
            if (!sources.empty()) {
                display += "\n来源：";
                for (const auto& source : sources) display += source.get("filename", "").asString() + " ";
            }
            Json::Value card;
            card["kind"] = "answer";
            card["title"] = "健康说明";
            card["low_confidence"] = true;
            card["speech"] = spoken;
            card["display"] = display;
            card["leaves_device"] = false;
            Json::Value names = Json::arrayValue;
            for (const auto& source : sources) names.append(source.get("filename", "").asString());
            card["sources"] = names;
            stamp_display_scope(card);
            display_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), card)));
        } else {
            publish_display_card("answer", "健康说明", spoken, display, false);
        }
        publish_text(display, generation, true, spoken, generation != generation_.load(), tts_already_streamed);
        Json::Value route_event;
        route_event["target"] = cloud_adopted ? "cloud" : route.target;
        route_event["reason"] = route.reason;
        route_event["privacy"] = route.privacy;
        route_event["complexity"] = route.score;
        route_event["network"] = network;
        if (last_metrics.ttft_ms > 0.0) route_event["ttft_ms"] = std::round(last_metrics.ttft_ms * 10.0) / 10.0;
        if (last_metrics.first_sentence_ms > 0.0) route_event["first_sentence_ms"] = std::round(last_metrics.first_sentence_ms * 10.0) / 10.0;
        if (last_metrics.total_ms > 0.0) route_event["total_ms"] = std::round(last_metrics.total_ms * 10.0) / 10.0;
        route_event["streamed_tts"] = tts_already_streamed;
        route_event["rag_skipped"] = rag_skipped;
        {
            std::lock_guard<std::mutex> hlk(history_mutex_);
            route_event["history_compacted"] = history_.size() > static_cast<size_t>(std::max<int64_t>(recent_verbatim_turns_, 1)) * 2;
        }
        route_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), route_event)));
    }

    struct PendingHitl {
        std::string description;
        std::string time;
        bool medication = false;
        std::vector<std::string> channels;
        std::chrono::steady_clock::time_point deadline;
    };

    void schedule_reminder(const Json::Value& task, const std::string& time_text,
                           const std::string& description, uint64_t generation) {
        Json::Value event;
        event["op"] = "schedule";
        event["task"] = task;
        Json::StreamWriterBuilder compact;
        compact["indentation"] = "";
        compact["emitUTF8"] = true;
        std::ofstream journal(reminder_path_, std::ios::app);
        journal << Json::writeString(compact, event) << "\n";
        journal.flush();
        Json::Value card;
        card["kind"] = "reminder";
        card["title"] = task.get("medication", false).asBool() ? "用药提醒" : "定时提醒";
        card["time"] = time_text;
        card["description"] = description;
        card["leaves_device"] = false;
        const auto speech = "已设置每天 " + time_text + " 的提醒。";
        continuity_->complete(speech);
        reminder_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), card)));
        publish_trace();
        publish_text(speech, generation);
    }

    void request_reminder_approval(const Json::Value& task, const std::string& time_text,
                                   const std::string& description, uint64_t generation) {
        const bool medication = task.get("medication", false).asBool();
        // Medication reminders are only confirmable on a logged-in private web
        // device; ordinary reminders additionally accept the voice phrase.
        std::vector<std::string> channels = medication ? std::vector<std::string>{"web"}
                                                       : std::vector<std::string>{"voice", "web"};
        const auto request_id = "hitl-" + std::to_string(generation) + "-" +
                                std::to_string(static_cast<long long>(std::time(nullptr)));
        PendingHitl pending;
        pending.description = description;
        pending.time = time_text;
        pending.medication = medication;
        pending.channels = channels;
        pending.deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(static_cast<long long>(hitl_ttl_sec_ * 1000));
        {
            std::lock_guard<std::mutex> guard(hitl_mutex_);
            pending_hitl_[request_id] = pending;
        }
        append_hitl_audit("requested", request_id, description, time_text, medication);
        Json::Value request;
        request["request_id"] = request_id;
        request["action"] = "schedule_reminder";
        Json::Value payload;
        payload["description"] = description;
        payload["time"] = time_text;
        payload["medication"] = medication;
        request["payload"] = payload;
        Json::Value channel_json(Json::arrayValue);
        for (const auto& channel : channels) channel_json.append(channel);
        request["channels"] = channel_json;
        request["expires_in_sec"] = hitl_ttl_sec_;
        request["created_at"] = static_cast<Json::Int64>(std::time(nullptr));
        hitl_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), request)));
        const auto method = medication ? "请在网页控制端核对后确认。" : "请说“确认设置”，或在网页控制端确认。";
        const auto speech = "尚未设置提醒。计划每天 " + time_text + " 提醒：" + description + "。" + method;
        continuity_->complete(speech);
        publish_trace();
        publish_text(speech, generation);
    }

    bool handle_hitl_voice(const std::string& text, const std::function<uint64_t()>& take_turn) {
        auto clean = trim(text);
        const auto stripped = std::string("。！!，, ");
        while (!clean.empty() && stripped.find(clean.back()) != std::string::npos) clean.pop_back();
        bool confirm = clean == "确认设置";
        bool cancel = clean == "取消设置" || clean == "不设置";
        if (!confirm && !cancel) return false;
        PendingHitl pending;
        std::string request_id;
        {
            std::lock_guard<std::mutex> guard(hitl_mutex_);
            // Voice confirmation only when exactly one reminder is pending; with
            // several outstanding requests the phrase would target an arbitrary
            // one, so require the user to confirm via the web console instead.
            if (pending_hitl_.size() == 1) {
                pending = pending_hitl_.begin()->second;
                request_id = pending_hitl_.begin()->first;
            } else if (pending_hitl_.size() > 1) {
                request_id = "__ambiguous__";
            }
        }
        const auto generation = take_turn();
        if (request_id == "__ambiguous__") {
            const auto speech = "有多条待确认提醒，请在网页控制端逐条核对确认。";
            continuity_->complete(speech);
            publish_trace();
            publish_text(speech, generation);
            return true;
        }
        if (request_id.empty()) {
            const auto speech = "当前没有待确认的提醒。";
            continuity_->complete(speech);
            publish_trace();
            publish_text(speech, generation);
            return true;
        }
        if (std::find(pending.channels.begin(), pending.channels.end(), "voice") == pending.channels.end()) {
            const auto speech = "这条用药提醒需要在网页控制端核对确认。";
            continuity_->complete(speech);
            publish_trace();
            publish_text(speech, generation);
            return true;
        }
        std::string status;
        resolve_hitl(request_id, confirm, "voice", status);
        const auto speech = status == "approved" ? "好的，提醒已设置。"
                            : status == "rejected" ? "好的，已取消这条提醒。"
                            : "这条确认已失效，请重新发起提醒。";
        continuity_->complete(speech);
        publish_trace();
        publish_text(speech, generation);
        return true;
    }

    static bool parse_reminder_time(const std::string& text, int& hour, int& minute) {
        std::smatch time_match;
        // Use UTF-8 safe alternation (?:点|时|:|：) instead of byte character class [点时:：]
        // so punctuation like "，" (0xEF 0xBC 0x8C) never false-matches "：" (0xEF 0xBC 0x9A).
        std::regex numeric_time("([0-2]?[0-9])\\s*(?:点|时|:|：)\\s*([0-5]?[0-9])?");
        if (std::regex_search(text, time_match, numeric_time)) {
            hour = std::stoi(time_match[1].str());
            minute = time_match[2].matched ? std::stoi(time_match[2].str()) : 0;
        } else if (text.find("早上") != std::string::npos) hour = 8;
        else if (text.find("中午") != std::string::npos) hour = 12;
        else if (text.find("晚上") != std::string::npos) hour = 20;
        return hour >= 0 && hour <= 23 && minute >= 0 && minute <= 59;
    }

    void append_hitl_audit(const std::string& event, const std::string& request_id,
                           const std::string& description, const std::string& time_text, bool medication) {
        std::ofstream audit(runtime_root_ / "human_approval_audit.jsonl", std::ios::app);
        if (!audit) return;
        Json::Value row;
        row["ts"] = static_cast<Json::Int64>(std::time(nullptr));
        row["event"] = event;
        row["request_id"] = request_id;
        row["action"] = "schedule_reminder";
        Json::Value payload;
        payload["description"] = description;
        payload["time"] = time_text;
        payload["medication"] = medication;
        Json::StreamWriterBuilder compact;
        compact["indentation"] = "";
        row["payload_sha256"] = med_agent_cpp::sha256_prefix16(Json::writeString(compact, payload));
        audit << Json::writeString(compact, row) << "\n";
        audit.flush();
    }

    void resolve_hitl(const std::string& request_id, bool approved, const std::string& channel,
                      std::string& status) {
        PendingHitl pending;
        {
            std::lock_guard<std::mutex> guard(hitl_mutex_);
            auto it = pending_hitl_.find(request_id);
            if (it == pending_hitl_.end()) { status = "stale"; }
            else { pending = it->second; pending_hitl_.erase(it); }
        }
        if (status == "stale") {
            Json::Value result;
            result["request_id"] = request_id;
            result["status"] = status;
            hitl_result_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), result)));
            return;
        }
        if (std::chrono::steady_clock::now() >= pending.deadline) {
            append_hitl_audit("expired", request_id, pending.description, pending.time, pending.medication);
            status = "expired";
        } else if (std::find(pending.channels.begin(), pending.channels.end(), channel) == pending.channels.end()) {
            status = "channel_not_allowed";
        } else {
            status = approved ? "approved" : "rejected";
        }
        Json::Value result;
        result["request_id"] = request_id;
        result["approved"] = approved;
        result["status"] = status;
        result["description"] = pending.description;
        if (status == "approved") {
            int hour = -1, minute = 0;
            if (!parse_reminder_time(pending.description, hour, minute)) {
                result["approved"] = false;
                result["status"] = status = "invalid_schedule";
                result["message"] = "提醒时间无法解析，未写入本地提醒日志";
                hitl_result_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), result)));
                return;
            }
            Json::Value task;
            task["id"] = "med-" + request_id;
            task["description"] = pending.description;
            task["created"] = std::to_string(std::time(nullptr));
            task["time"] = pending.time;
            task["medication"] = pending.medication;
            Json::Value event;
            event["op"] = "schedule";
            event["task"] = task;
            std::ofstream journal(reminder_path_, std::ios::app);
            journal << Json::writeString(Json::StreamWriterBuilder(), event) << "\n";
            journal.flush();
            result["message"] = "用药提醒已确认并写入本地提醒日志";
        } else if (status == "rejected") {
            result["message"] = "已拒绝，用药提醒未写入";
        }
        append_hitl_audit(status, request_id, pending.description, pending.time, pending.medication);
        hitl_result_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), result)));
        publish_status(status == "approved" ? "hitl_approved" : "hitl_rejected");
    }

    void on_hitl_tick() {
        if (!hitl_reminder_confirm_) return;
        std::vector<std::pair<std::string, PendingHitl>> expired;
        {
            std::lock_guard<std::mutex> guard(hitl_mutex_);
            const auto now = std::chrono::steady_clock::now();
            for (auto it = pending_hitl_.begin(); it != pending_hitl_.end();) {
                if (now >= it->second.deadline) { expired.emplace_back(it->first, it->second); it = pending_hitl_.erase(it); }
                else ++it;
            }
        }
        for (const auto& entry : expired) {
            const auto& request_id = entry.first;
            append_hitl_audit("expired", request_id, entry.second.description, entry.second.time, entry.second.medication);
            Json::Value result;
            result["request_id"] = request_id;
            result["status"] = "expired";
            hitl_result_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), result)));
        }
    }

    void on_hitl_approval(const std::string& payload) {
        Json::Value decision; Json::CharReaderBuilder builder; std::string errors;
        std::istringstream in(payload);
        if (!Json::parseFromStream(builder, in, &decision, &errors)) return;
        const auto id = decision.get("request_id", "").asString();
        const bool approved = decision.get("approved", false).asBool();
        if (id.empty()) return;
        std::string status;
        resolve_hitl(id, approved, decision.get("channel", "web").asString(), status);
    }

    std::string mode_ = "offline";
    std::string llama_url_;
    std::string package_share_;
    fs::path kb_root_;
    fs::path runtime_root_;
    fs::path reminder_path_;
    fs::path profile_path_;
    Json::Value patient_profile_;
    mutable std::mutex profile_mutex_;
    struct PendingSlot {
        bool active = false;
        std::string description;
        std::chrono::steady_clock::time_point deadline{};
    };
    PendingSlot pending_slot_;
    std::unique_ptr<med_agent_cpp::ContinuityStore> continuity_;
    int64_t rag_top_k_ = 2;
    size_t rag_snippet_bytes_ = 720;
    bool adaptive_rag_enabled_ = true;
    int64_t max_history_ = 6;
    int64_t recent_verbatim_turns_ = 2;
    size_t context_budget_bytes_ = 2600;
    int64_t max_tokens_ = 256;
    std::vector<std::pair<std::string, std::string>> history_;
    mutable std::mutex history_mutex_;
    std::vector<KbDoc> kb_docs_;
    Json::Value med_rules_;
    bool rag_enabled_ = true;
    bool stream_enabled_ = true;
    bool cascade_enabled_ = true;
    std::atomic<uint64_t> generation_{0};
    std::atomic<bool> brain_stopped_{false};
    std::atomic<bool> interface_wake_pending_{false};
    std::atomic<bool> net_probing_{false};
    std::mutex net_mutex_;
    std::string probed_network_quality_ = "good";
    double probed_rtt_ms_ = -1.0;
    rclcpp::TimerBase::SharedPtr net_probe_timer_;
    rclcpp::Subscription<String>::SharedPtr power_wake_sub_;
    rclcpp::Subscription<String>::SharedPtr device_reg_sub_;
    rclcpp::Subscription<String>::SharedPtr device_hb_sub_;
    bool power_apply_ = false;
    double power_idle_sec_ = 600.0;
    int local_brain_pid_ = 0;
    std::string local_brain_command_;
    std::chrono::steady_clock::time_point last_interaction_{};
    std::chrono::steady_clock::time_point last_heartbeat_{};
    rclcpp::TimerBase::SharedPtr power_timer_;
    rclcpp::Publisher<String>::SharedPtr power_pub_;
    std::mutex process_mutex_;
    std::mutex hitl_mutex_;
    std::mutex health_mutex_;
    std::string health_packet_;
    std::chrono::steady_clock::time_point health_packet_at_{};
    std::string active_input_;
    Json::Value graph_data_;
    std::unordered_map<std::string, PendingHitl> pending_hitl_;
    bool hitl_reminder_confirm_ = false;
    double hitl_ttl_sec_ = 45.0;
    rclcpp::TimerBase::SharedPtr hitl_timer_;
    rclcpp::Subscription<String>::SharedPtr asr_sub_, interrupt_sub_, hitl_approval_sub_, timeline_sub_;
    rclcpp::Publisher<String>::SharedPtr asr_pub_, text_pub_, text_stream_pub_, tts_pub_, sentence_pub_;
    rclcpp::Publisher<String>::SharedPtr task_done_pub_, voice_done_pub_, status_pub_, route_pub_;
    rclcpp::Publisher<String>::SharedPtr sources_pub_, capture_pub_, vital_pub_, reminder_pub_, display_pub_, hitl_pub_, hitl_result_pub_, trace_pub_;
};

int main(int argc, char** argv) {
    curl_global_init(CURL_GLOBAL_DEFAULT);
    rclcpp::init(argc, argv);
    auto node = std::make_shared<AgentCppNode>();
    rclcpp::executors::MultiThreadedExecutor executor(rclcpp::ExecutorOptions(), 3);
    executor.add_node(node);
    executor.spin();
    executor.remove_node(node);
    rclcpp::shutdown();
    curl_global_cleanup();
    return 0;
}
