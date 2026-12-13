#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <ament_index_cpp/get_package_share_directory.hpp>
#include "med_agent_cpp/continuity/patent_runtime.h"
#include <jsoncpp/json/json.h>
#include <curl/curl.h>

#include <algorithm>
#include <atomic>
#include <chrono>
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
        declare_parameter("rag_top_k", 3);
        declare_parameter("max_history_turns", 6);
        declare_parameter("stream_enabled", true);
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
        max_history_ = std::clamp<int64_t>(get_parameter("max_history_turns").as_int(), 1, 12);
        stream_enabled_ = get_parameter("stream_enabled").as_bool();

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
        load_graph();

        const auto ros_home = std::getenv("ROS_HOME") ? std::getenv("ROS_HOME") :
                              (std::string(std::getenv("HOME") ? std::getenv("HOME") : ".") + "/.ros");
        runtime_root_ = fs::path(ros_home) / "med_agent_runtime";
        fs::create_directories(runtime_root_);
        reminder_path_ = runtime_root_ / "reminder_wal.jsonl";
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

        asr_sub_ = create_subscription<String>("/asr_result", 10,
            [this](String::ConstSharedPtr msg) { on_text(msg->data, false); });
        interrupt_sub_ = create_subscription<String>("/asr_interrupt", 10,
            [this](String::ConstSharedPtr msg) { on_text(msg->data, true); });
        hitl_approval_sub_ = create_subscription<String>("/hitl_approval", 10,
            [this](String::ConstSharedPtr msg) { on_hitl_approval(msg->data); });
        asr_pub_ = create_publisher<String>("/asr_result", 10);
        text_pub_ = create_publisher<String>("/text_response", 10);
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
        RCLCPP_INFO(get_logger(), "C++ Agent ready; llama=%s mode=%s rag=%s kb=%s",
                    llama_url_.c_str(), mode_.c_str(), rag_enabled_ ? "on" : "off", kb_root_.c_str());
    }

private:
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
        // NOTE: spoken blood-pressure repair (e.g. "是比" -> "十比") is applied
        // only inside record_vital, where it is contextually correct. Applying
        // it to every utterance corrupts ordinary questions such as
        // "血压比较时要注意什么" before they reach the router/model.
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
                      const std::string& spoken = {}, bool keep_current = false) {
        if (!keep_current && generation != generation_.load()) return;
        const auto speech = spoken.empty() ? text : spoken;
        const std::string turn = std::to_string(generation);
        sentence_pub_->publish(String().set__data("__STREAM_START__:" + turn));
        for (const auto& part : sentences(speech)) {
            if (!keep_current && generation != generation_.load()) break;
            sentence_pub_->publish(String().set__data(part));
        }
        sentence_pub_->publish(String().set__data("__STREAM_END__:" + turn));
        text_pub_->publish(String().set__data(text));
        if (speak && !stream_enabled_) tts_pub_->publish(String().set__data(speech));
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
            history_.emplace_back("user", active_input_);
            history_.emplace_back("assistant", text);
            const auto limit = static_cast<size_t>(std::max<int64_t>(max_history_, 1)) * 2;
            if (history_.size() > limit) history_.erase(history_.begin(), history_.end() - static_cast<std::ptrdiff_t>(limit));
        }
        publish_status("idle");
    }

    std::string retrieve(const std::string& query, Json::Value& sources) const {
        if (!rag_enabled_ || !fs::exists(kb_root_)) return {};
        std::vector<std::pair<size_t, fs::path>> scored;
        std::vector<std::string> terms;
        for (size_t i = 0; i < query.size();) {
            unsigned char c = static_cast<unsigned char>(query[i]);
            size_t width = c < 0x80 ? 1 : ((c & 0xE0) == 0xC0 ? 2 : ((c & 0xF0) == 0xE0 ? 3 : 4));
            if (c >= 0x80) terms.push_back(query.substr(i, std::min(width, query.size() - i)));
            else if (std::isalnum(c)) {
                size_t j = i + 1;
                while (j < query.size() && std::isalnum(static_cast<unsigned char>(query[j]))) ++j;
                if (j - i > 1) terms.push_back(query.substr(i, j - i));
                i = j;
                continue;
            }
            i += width;
        }
        std::error_code ec;
        for (fs::recursive_directory_iterator it(kb_root_, ec), end; it != end && !ec; it.increment(ec)) {
            if (!it->is_regular_file() || it->path().extension() != ".md") continue;
            std::ifstream file(it->path());
            std::string content((std::istreambuf_iterator<char>(file)), {});
            size_t score = 0;
            for (const auto& term : terms) {
                size_t pos = 0;
                while ((pos = content.find(term, pos)) != std::string::npos) { ++score; pos += term.size(); }
            }
            if (score) scored.emplace_back(score, it->path());
        }
        std::sort(scored.begin(), scored.end(), [](const auto& a, const auto& b) { return a.first > b.first; });
        std::string context;
        sources = Json::Value(Json::arrayValue);
        for (size_t i = 0; i < std::min<size_t>(scored.size(), rag_top_k_); ++i) {
            std::ifstream file(scored[i].second);
            std::string content((std::istreambuf_iterator<char>(file)), {});
            if (content.size() > 1600) content.resize(1600);
            context += "\n[来源 " + scored[i].second.filename().string() + "]\n" + content + "\n";
            Json::Value source;
            source["filename"] = scored[i].second.filename().string();
            source["score"] = static_cast<Json::UInt64>(scored[i].first);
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

    std::string complete(const std::string& query, const std::string& context, uint64_t generation, bool use_cloud = false) {
        Json::Value body;
        body["model"] = "local-model";
        body["stream"] = false;
        body["temperature"] = 0.4;
        body["max_tokens"] = 512;
        body["chat_template_kwargs"]["enable_thinking"] = false;
        body["messages"] = Json::Value(Json::arrayValue);
        Json::Value system;
        system["role"] = "system";
        system["content"] = "你是运行在端侧的健康助手，不替代医生诊断或开药。只用用户和检索材料支持回答；不确定时明确说明。\n" + context;
        body["messages"].append(system);
        const auto history_limit = static_cast<size_t>(std::max<int64_t>(max_history_, 1)) * 2;
        const auto history_begin = history_.size() > history_limit ? history_.size() - history_limit : 0;
        for (size_t index = history_begin; index < history_.size(); ++index) {
            Json::Value prior;
            prior["role"] = history_[index].first;
            prior["content"] = use_cloud
                                   ? continuity_->redact_originals(
                                         med_agent_cpp::sanitize_for_cloud(history_[index].second).text)
                                   : history_[index].second;
            body["messages"].append(prior);
        }
        Json::Value user;
        user["role"] = "user";
        user["content"] = query;
        body["messages"].append(user);
        const auto payload = Json::writeString(Json::StreamWriterBuilder(), body);
        std::string response;
        std::string cloud_body;
        CURL* curl = curl_easy_init();
        if (!curl) return {};
        struct curl_slist* headers = nullptr;
        headers = curl_slist_append(headers, "Content-Type: application/json");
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
        curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
        curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, append_body);
        curl_easy_setopt(curl, CURLOPT_WRITEDATA, &response);
        curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 4L);
        curl_easy_setopt(curl, CURLOPT_TIMEOUT, 75L);
        curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
        std::pair<std::atomic<uint64_t>*, uint64_t> progress{&generation_, generation};
        curl_easy_setopt(curl, CURLOPT_XFERINFOFUNCTION, cancel_stale_request);
        curl_easy_setopt(curl, CURLOPT_XFERINFODATA, &progress);
        curl_easy_setopt(curl, CURLOPT_NOPROGRESS, 0L);
        const auto code = curl_easy_perform(curl);
        long status = 0;
        curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);
        curl_slist_free_all(headers);
        curl_easy_cleanup(curl);
        if (code != CURLE_OK || status < 200 || status >= 300) {
            RCLCPP_WARN(get_logger(), "LLM request failed code=%d http=%ld", code, status);
            return {};
        }
        Json::CharReaderBuilder builder;
        Json::Value parsed;
        std::string errors;
        std::istringstream input(response);
        if (!Json::parseFromStream(builder, input, &parsed, &errors)) return {};
        const auto content = parsed["choices"][0]["message"]["content"].asString();
        if (!content.empty()) return content;
        return parsed["choices"][0]["message"].get("reasoning_content", "").asString();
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

    bool record_vital(const std::string& raw, uint64_t generation) {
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
        } else {
            return false;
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

    bool mentions_known_drug(const std::string& text) const {
        const auto path = fs::path(std::getenv("MED_AGENT_WS") ? std::getenv("MED_AGENT_WS") : "") /
                          "src/med_agent/config/medication_safety_rules.json";
        std::ifstream input(path);
        if (!input) return false;
        Json::Value rules;
        Json::CharReaderBuilder builder;
        std::string errors;
        if (!Json::parseFromStream(builder, input, &rules, &errors) || !rules["drugs"].isObject()) return false;
        for (const auto& name : rules["drugs"].getMemberNames()) {
            if (text.find(name) != std::string::npos) return true;
            for (const auto& alias : rules["drugs"][name].get("aliases", Json::arrayValue)) {
                const auto label = alias.asString();
                if (!label.empty() && text.find(label) != std::string::npos) return true;
            }
        }
        return false;
    }

    std::string medication_block_reason(const std::string& text) const {
        const auto path = fs::path(std::getenv("MED_AGENT_WS") ? std::getenv("MED_AGENT_WS") : "") /
                          "src/med_agent/config/medication_safety_rules.json";
        std::ifstream input(path);
        if (!input) return {};
        Json::Value rules;
        Json::CharReaderBuilder builder;
        std::string errors;
        if (!Json::parseFromStream(builder, input, &rules, &errors) || !rules["drugs"].isObject()) return {};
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
        const bool skin_capture = contains_any(text, {"拍照", "看皮肤", "皮肤检查", "皮疹", "红疹"}) ||
                                  (text.find("皮肤") != std::string::npos && contains_any(text, {"看", "拍", "检查"}));
        if (skin_capture) {
            const auto generation = take_turn();
            capture_pub_->publish(String().set__data(text));
            close_fast(text, "skin_check", "图像采集由本地工具闭环",
                       "我准备拍摄，请确认画面中只有需要检查的皮肤区域，并保持光线充足。", generation);
            return;
        }
        if ((text.find("记录") != std::string::npos || text.find("记一下") != std::string::npos) &&
            record_vital(text, take_turn())) return;
        if (contains_any(text, {"设备自检", "查看设备"})) {
            const auto generation = take_turn();
            const auto trace = continuity_->trace();
            const auto device = trace.get("device", Json::objectValue);
            const auto speech = "设备" + device.get("id", "未知").asString() + "，类型"
                                + device.get("type", "未知").asString() + "，场景"
                                + device.get("scene", "未知").asString() + "。";
            close_fast(text, "device_check", "设备自检由本地工具闭环", speech, generation);
            return;
        }
        if (contains_any(text, {"提醒", "闹钟"}) && contains_any(text, {"点", "早上", "晚上", "中午"})) {
            const auto generation = take_turn();
            const auto intent = med_agent_cpp::classify_intent(text);
            const auto route = med_agent_cpp::decide_route(text, intent, 1, "good", false);
            continuity_->begin_task(text, intent, route);
            std::smatch time_match;
            std::regex numeric_time("([0-2]?[0-9])\\s*[点时:：]\\s*([0-5]?[0-9])?");
            int hour = -1, minute = 0;
            if (std::regex_search(text, time_match, numeric_time)) {
                hour = std::stoi(time_match[1].str());
                if (time_match[2].matched) minute = std::stoi(time_match[2].str());
            } else if (text.find("早上") != std::string::npos) hour = 8;
            else if (text.find("中午") != std::string::npos) hour = 12;
            else if (text.find("晚上") != std::string::npos) hour = 20;
            if (hour >= 0 && hour <= 23 && minute <= 59) {
                Json::Value task;
                task["id"] = "rem-cpp-" + std::to_string(generation);
                task["description"] = text;
                std::ostringstream time;
                time << std::setw(2) << std::setfill('0') << hour << ":" << std::setw(2) << minute;
                task["time"] = time.str();
                task["created"] = std::to_string(std::time(nullptr));
                task["medication"] = contains_any(text, {"药", "服用", "胶囊"}) || mentions_known_drug(text);
                const auto blocked = medication_block_reason(text);
                if (!blocked.empty()) {
                    std::ofstream audit(runtime_root_ / "medication_reminder_audit.jsonl", std::ios::app);
                    Json::Value row;
                    row["audit_id"] = "aud-voice-" + std::to_string(generation);
                    row["summary"] = text;
                    row["decision"] = "blocked";
                    row["text"] = text;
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
                    request_reminder_approval(task, time.str(), text, generation);
                    return;
                }
                schedule_reminder(task, time.str(), text, generation);
                return;
            }
        }

        const auto intent = med_agent_cpp::classify_intent(text);
        const auto network = get_parameter("network_quality").as_string();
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
        const auto lexical_context = retrieve(model_text, sources);
        const auto graph = graph_context(model_text, sources);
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
        std::string answer;
        if (route.target == "cloud" && forced.empty()) {
            const auto cloud_context = med_agent_cpp::sanitize_for_cloud(context).text;
            const auto cloud_answer = complete(cloud_text, cloud_context, generation, true);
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
        if (!cloud_adopted) {
            answer = forced.empty() ? complete(model_text, context, generation) : forced;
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
        const bool escalate = !lease_kept && !cloud_unavailable && !cloud_adopted && !gate.passed &&
                              route.privacy != "critical" && route.allow_cloud;
        if (escalate) {
            const auto cloud_query = cloud_text;
            const auto cloud_answer = complete(cloud_query, context, generation, true);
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
        if (!gate.passed && !cloud_adopted) {
            spoken = answer.size() > 48 ? utf8_prefix(answer, 48) : answer;
            spoken += "。仅供参考，不能替代就医。";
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
        publish_text(display, generation, true, spoken, generation != generation_.load());
        Json::Value route_event;
        route_event["target"] = route.target;
        route_event["reason"] = route.reason;
        route_event["privacy"] = route.privacy;
        route_event["complexity"] = route.score;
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
        std::ofstream journal(reminder_path_, std::ios::app);
        journal << Json::writeString(Json::StreamWriterBuilder(), event) << "\n";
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
        std::regex numeric_time("([0-2]?[0-9])\\s*[点时:：]\\s*([0-5]?[0-9])?");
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
    std::unique_ptr<med_agent_cpp::ContinuityStore> continuity_;
    int64_t rag_top_k_ = 3;
    int64_t max_history_ = 6;
    std::vector<std::pair<std::string, std::string>> history_;
    bool rag_enabled_ = true;
    bool stream_enabled_ = true;
    std::atomic<uint64_t> generation_{0};
    std::atomic<bool> brain_stopped_{false};
    std::atomic<bool> interface_wake_pending_{false};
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
    rclcpp::Publisher<String>::SharedPtr asr_pub_, text_pub_, tts_pub_, sentence_pub_;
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
