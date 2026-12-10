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
        declare_parameter("debug_local_answer", "");
        declare_parameter("power_idle_sec", 600.0);
        declare_parameter("power_apply", false);
        declare_parameter("local_brain_pid", 0);
        declare_parameter("local_brain_command", "");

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
        load_graph();

        const auto ros_home = std::getenv("ROS_HOME") ? std::getenv("ROS_HOME") :
                              (std::string(std::getenv("HOME") ? std::getenv("HOME") : ".") + "/.ros");
        runtime_root_ = fs::path(ros_home) / "med_agent_runtime";
        fs::create_directories(runtime_root_);
        reminder_path_ = runtime_root_ / "reminder_wal.jsonl";
        continuity_ = std::make_unique<med_agent_cpp::ContinuityStore>((runtime_root_ / "continuity").string());
        continuity_->register_device("jetson-orin-nano", "edge_voice", "home_care");
        power_apply_ = get_parameter("power_apply").as_bool();
        power_idle_sec_ = std::max(0.2, get_parameter("power_idle_sec").as_double());
        local_brain_pid_ = static_cast<int>(get_parameter("local_brain_pid").as_int());
        local_brain_command_ = get_parameter("local_brain_command").as_string();
        last_interaction_ = std::chrono::steady_clock::now();
        power_pub_ = create_publisher<String>("/power_state", rclcpp::QoS(1).reliable().transient_local());
        power_timer_ = create_wall_timer(std::chrono::milliseconds(500), [this] { on_power_tick(); });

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
        reminder_pub_ = create_publisher<String>("/reminder_card", 10);
        hitl_pub_ = create_publisher<String>("/hitl_approval_request", rclcpp::QoS(1).transient_local());
        hitl_result_pub_ = create_publisher<String>("/hitl_approval_result", 10);
        trace_pub_ = create_publisher<String>("/continuity_trace", rclcpp::QoS(1).reliable().transient_local());

        publish_status("ready");
        publish_trace();
        RCLCPP_INFO(get_logger(), "C++ Agent ready; llama=%s mode=%s rag=%s kb=%s",
                    llama_url_.c_str(), mode_.c_str(), rag_enabled_ ? "on" : "off", kb_root_.c_str());
    }

private:
    void on_text(const std::string& text, bool interrupted) {
        const auto clean = trim(text);
        if (clean.empty()) return;
        last_interaction_ = std::chrono::steady_clock::now();
        wake_local_brain();
        RCLCPP_INFO(get_logger(), "C++ Agent input bytes=%zu interrupt=%s",
                    clean.size(), interrupted ? "true" : "false");
        const auto generation = generation_.fetch_add(1) + 1;
        std::thread([this, clean, interrupted, generation]() {
            process(clean, interrupted, generation);
        }).detach();
    }

    void publish_power(const std::string& phase) {
        Json::Value state;
        state["phase"] = phase;
        state["cloud_first"] = phase == "deep_idle";
        state["monitor_interval_sec"] = phase == "deep_idle" ? 30 : 5;
        state["brain_pid"] = local_brain_pid_;
        power_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), state)));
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

    void wake_local_brain() {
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
        publish_power("awake");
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
                      const std::string& spoken = {}) {
        if (generation != generation_.load()) return;
        const auto speech = spoken.empty() ? text : spoken;
        const std::string turn = std::to_string(generation);
        sentence_pub_->publish(String().set__data("__STREAM_START__:" + turn));
        for (const auto& part : sentences(speech)) {
            if (generation != generation_.load()) break;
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

    std::string medication_block_reason(const std::string& text) const {
        const auto path = fs::path(std::getenv("MED_AGENT_WS") ? std::getenv("MED_AGENT_WS") : "") /
                          "src/med_agent/config/medication_safety_rules.json";
        std::ifstream input(path);
        if (!input) return {};
        Json::Value rules;
        Json::CharReaderBuilder builder;
        std::string errors;
        if (!Json::parseFromStream(builder, input, &rules, &errors) || !rules["drugs"].isObject()) return {};
        const bool pregnancy = text.find("孕") != std::string::npos || text.find("哺乳") != std::string::npos;
        std::smatch match;
        const int dose = std::regex_search(text, match, std::regex("([0-9]+)\\s*(?:mg|毫克)"))
                             ? std::stoi(match[1].str()) : 0;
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
        for (const auto& name : rules["drugs"].getMemberNames()) {
            if (text.find(name) == std::string::npos) continue;
            const auto& drug = rules["drugs"][name];
            const int limit = drug.get("max_single_dose_mg", 0).asInt();
            const int daily = drug.get("max_daily_dose_mg", 0).asInt();
            if (dose > 0 && limit > 0 && dose > limit) {
                return name + "单次" + std::to_string(dose) + "mg超过上限" + std::to_string(limit) + "mg";
            }
            if (dose > 0 && daily > 0 && dose * times_per_day > daily) {
                return name + "每日" + std::to_string(dose * times_per_day) + "mg超过上限" + std::to_string(daily) + "mg";
            }
            if (text.find("过敏") != std::string::npos) {
                for (const auto& keyword : rules.get("allergy_keyword_map", Json::objectValue).get(name, Json::arrayValue)) {
                    const auto label = keyword.asString();
                    if (!label.empty() && text.find(label) != std::string::npos) {
                        return name + "与已提及的过敏史冲突";
                    }
                }
            }
            if (pregnancy && drug.get("contraindicated_pregnant", false).asBool()) {
                return name + "对孕哺人群属于禁忌";
            }
            for (const auto& condition : drug.get("contraindicated_conditions", Json::arrayValue)) {
                const auto label = condition.asString();
                if (!label.empty() && text.find(label) != std::string::npos) {
                    return name + "与已提及的" + label + "存在禁忌";
                }
            }
            for (const auto& interaction : drug.get("interactions", Json::arrayValue)) {
                const auto other = interaction.get("with_drug", "").asString();
                if (!other.empty() && text.find(other) != std::string::npos) {
                    return name + "与" + other + "有相互作用：" + interaction.get("risk", "").asString();
                }
            }
        }
        for (const auto& name : rules["drugs"].getMemberNames()) {
            if (text.find(name) == std::string::npos) continue;
            const auto category = rules["drugs"][name].get("category", "").asString();
            if (category.empty()) continue;
            for (const auto& other : rules["drugs"].getMemberNames()) {
                if (other == name || text.find(other) == std::string::npos) continue;
                if (rules["drugs"][other].get("category", "").asString() != category) continue;
                std::string risk = "同类药物重复使用，副作用叠加";
                for (const auto& group : rules.get("category_duplicate_groups", Json::arrayValue)) {
                    if (group.get("category", "").asString() == category) risk = group.get("risk", risk).asString();
                }
                return name + "与" + other + "同类（" + category + "）：" + risk;
            }
        }
        return {};
    }

    void process(const std::string& text, bool interrupted, uint64_t generation) {
        std::lock_guard<std::mutex> lock(process_mutex_);
        if (generation != generation_.load()) return;
        active_input_ = text;
        publish_status(interrupted ? "interrupted" : "thinking");
        const auto lower_emergency = contains_any(text, {"胸痛", "喘不上气", "呼吸困难", "中风", "出血", "说不出话"});
        if (lower_emergency) {
            publish_text("这可能是需要立即处理的急症。请马上拨打120，并让身边的人陪同，不要自行驾车。", generation);
            return;
        }
        if (contains_any(text, {"拍照", "看皮肤", "皮肤检查", "皮疹", "红疹"})) {
            capture_pub_->publish(String().set__data(text));
            publish_text("我准备拍摄，请确认画面中只有需要检查的皮肤区域，并保持光线充足。", generation);
            return;
        }
        if (contains_any(text, {"提醒", "闹钟"}) && contains_any(text, {"点", "早上", "晚上", "中午"})) {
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
                task["medication"] = contains_any(text, {"药", "服用", "胶囊"});
                const auto blocked = medication_block_reason(text);
                if (!blocked.empty()) {
                    std::ofstream audit(runtime_root_ / "medication_reminder_audit.jsonl", std::ios::app);
                    Json::Value row;
                    row["text"] = text;
                    row["blocked"] = true;
                    row["reason"] = blocked;
                    audit << Json::writeString(Json::StreamWriterBuilder(), row) << "\n";
                    const auto speech = "这条用药提醒被安全护盾拦住了，不会写入。" + blocked + "。请按说明书剂量并咨询医生。";
                    continuity_->complete(speech);
                    publish_trace();
                    publish_text(speech, generation);
                    return;
                }
                if (task["medication"].asBool()) {
                    Json::Value request;
                    request["request_id"] = std::to_string(generation);
                    request["action"] = "schedule_reminder";
                    request["payload"]["description"] = text;
                    request["payload"]["medication"] = true;
                    {
                        std::lock_guard<std::mutex> guard(hitl_mutex_);
                        pending_hitl_[request["request_id"].asString()] = text;
                    }
                    hitl_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), request)));
                    const auto speech = "这是一条用药相关提醒。请在网页控制端核对提醒时间和内容后确认；确认前不会写入。";
                    continuity_->complete(speech);
                    publish_trace();
                    publish_text(speech, generation);
                    return;
                }
                Json::Value event;
                event["op"] = "schedule";
                event["task"] = task;
                std::ofstream journal(reminder_path_, std::ios::app);
                journal << Json::writeString(Json::StreamWriterBuilder(), event) << "\n";
                journal.flush();
                Json::Value card;
                card["kind"] = "reminder";
                card["title"] = task["medication"].asBool() ? "用药提醒" : "定时提醒";
                card["time"] = time.str();
                card["description"] = text;
                card["leaves_device"] = false;
                const auto speech = "已设置每天 " + time.str() + " 的提醒。";
                continuity_->complete(speech);
                reminder_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), card)));
                publish_trace();
                publish_text(speech, generation);
                return;
            }
        }

        const auto intent = med_agent_cpp::classify_intent(text);
        const auto network = get_parameter("network_quality").as_string();
        const bool has_media = text.find("data:image") != std::string::npos || text.find("/tmp/") != std::string::npos;
        auto route = med_agent_cpp::decide_route(text, intent, 1, network, has_media);
        const auto task_id = continuity_->begin_task(text, intent, route);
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
        if (!resume.empty()) context += "\n" + resume;
        if (!sources.empty()) {
            sources_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), sources)));
        }
        const auto forced = get_parameter("debug_local_answer").as_string();
        bool cloud_unavailable = false;
        bool cloud_adopted = false;
        std::string answer;
        if (route.target == "cloud" && forced.empty()) {
            const auto cloud_answer = complete(cloud_text, context, generation, true);
            if (!cloud_answer.empty()) {
                answer = cloud_answer;
                cloud_adopted = true;
                continuity_->note("routed_cloud_answer", "cloud");
            } else {
                continuity_->compensate("云端不可用");
                cloud_unavailable = true;
                context += "\n" + continuity_->resume_suffix();
                route.target = "local";
                route.reason = "云端不可用，补偿回端侧检查点";
            }
        }
        if (!cloud_adopted) {
            answer = forced.empty() ? complete(model_text, context, generation) : forced;
        }
        if (generation != generation_.load()) return;
        if (answer.empty()) {
            answer = context.empty() ? "我暂时无法连接可用的模型服务。你可以稍后重试，或补充更具体的问题。"
                                     : "我找到了相关资料，但模型暂时无法生成回答。请稍后重试。";
        }
        const double confidence = sources.empty() ? 0.4 : 0.9;
        const auto gate = med_agent_cpp::assess_cascade(answer, confidence, context);
        const bool escalate = !cloud_unavailable && !cloud_adopted && !gate.passed && route.privacy != "critical" && route.allow_cloud;
        if (escalate) {
            const auto cloud_query = cloud_text;
            const auto cloud_answer = complete(cloud_query, context, generation, true);
            if (!cloud_answer.empty()) {
                answer = cloud_answer;
                cloud_adopted = true;
                continuity_->note("cascade_cloud_answer", "cloud");
            } else {
                continuity_->note("cascade_escalate", gate.reason);
            }
        } else {
            continuity_->note(gate.passed ? "cascade_accept" : "cascade_keep_local", gate.reason);
        }
        continuity_->complete(answer);
        publish_trace();
        std::string spoken = answer;
        std::string display = answer;
        if (!gate.passed && !cloud_adopted) {
            spoken = answer.size() > 48 ? answer.substr(0, 48) : answer;
            spoken += "。仅供参考，不能替代就医。";
            if (!sources.empty()) {
                display += "\n来源：";
                for (const auto& source : sources) display += source.get("filename", "").asString() + " ";
            }
        }
        publish_text(display, generation, true, spoken);
        Json::Value route_event;
        route_event["target"] = route.target;
        route_event["reason"] = route.reason;
        route_event["privacy"] = route.privacy;
        route_event["complexity"] = route.score;
        route_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), route_event)));
    }

    void on_hitl_approval(const std::string& payload) {
        Json::Value decision; Json::CharReaderBuilder builder; std::string errors;
        std::istringstream in(payload);
        if (!Json::parseFromStream(builder, in, &decision, &errors)) return;
        const auto id = decision.get("request_id", "").asString();
        const bool approved = decision.get("approved", false).asBool();
        if (id.empty()) return;
        std::string description;
        {
            std::lock_guard<std::mutex> guard(hitl_mutex_);
            auto it = pending_hitl_.find(id);
            if (it == pending_hitl_.end()) return;
            description = it->second;
            pending_hitl_.erase(it);
        }
        Json::Value result; result["request_id"] = id; result["approved"] = approved;
        result["status"] = approved ? "approved" : "rejected";
        result["description"] = description;
        if (approved) {
            std::smatch time_match;
            std::regex numeric_time("([0-2]?[0-9])\\s*[点时:：]\\s*([0-5]?[0-9])?");
            int hour = -1, minute = 0;
            if (std::regex_search(description, time_match, numeric_time)) {
                hour = std::stoi(time_match[1].str());
                if (time_match[2].matched) minute = std::stoi(time_match[2].str());
            } else if (description.find("早上") != std::string::npos) hour = 8;
            else if (description.find("中午") != std::string::npos) hour = 12;
            else if (description.find("晚上") != std::string::npos) hour = 20;
            if (hour < 0 || hour > 23 || minute > 59) {
                result["approved"] = false;
                result["status"] = "invalid_schedule";
                result["message"] = "提醒时间无法解析，未写入本地提醒日志";
                hitl_result_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), result)));
                return;
            }
            Json::Value task; task["id"] = "med-" + id; task["description"] = description;
            task["created"] = std::to_string(std::time(nullptr));
            std::ostringstream due; due << std::setw(2) << std::setfill('0') << hour << ":" << std::setw(2) << minute;
            task["time"] = due.str(); task["medication"] = true;
            Json::Value event; event["op"] = "schedule"; event["task"] = task;
            std::ofstream journal(reminder_path_, std::ios::app);
            journal << Json::writeString(Json::StreamWriterBuilder(), event) << "\n";
            result["message"] = "用药提醒已确认并写入本地提醒日志";
        } else result["message"] = "已拒绝，用药提醒未写入";
        hitl_result_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), result)));
        publish_status(approved ? "hitl_approved" : "hitl_rejected");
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
    bool rag_enabled_ = true;
    bool stream_enabled_ = true;
    std::atomic<uint64_t> generation_{0};
    std::atomic<bool> brain_stopped_{false};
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
    std::string active_input_;
    Json::Value graph_data_;
    std::unordered_map<std::string, std::string> pending_hitl_;
    rclcpp::Subscription<String>::SharedPtr asr_sub_, interrupt_sub_, hitl_approval_sub_;
    rclcpp::Publisher<String>::SharedPtr asr_pub_, text_pub_, tts_pub_, sentence_pub_;
    rclcpp::Publisher<String>::SharedPtr task_done_pub_, voice_done_pub_, status_pub_, route_pub_;
    rclcpp::Publisher<String>::SharedPtr sources_pub_, capture_pub_, reminder_pub_, hitl_pub_, hitl_result_pub_, trace_pub_;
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
