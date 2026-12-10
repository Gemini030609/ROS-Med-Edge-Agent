#include "med_agent_cpp/continuity/patent_runtime.h"

#include <openssl/evp.h>

#include <cctype>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iomanip>
#ifndef _WIN32
#include <fcntl.h>
#include <unistd.h>
#endif
#include <random>
#include <regex>
#include <sstream>
#include <utility>

namespace fs = std::filesystem;

namespace med_agent_cpp {
namespace {

std::string now_iso() {
    const auto now = std::chrono::system_clock::now();
    const auto tt = std::chrono::system_clock::to_time_t(now);
    std::tm local{};
#ifdef _WIN32
    localtime_s(&local, &tt);
#else
    localtime_r(&tt, &local);
#endif
    std::ostringstream out;
    out << std::put_time(&local, "%Y-%m-%dT%H:%M:%S");
    return out.str();
}

double now_sec() {
    return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}

std::string short_id(const char* prefix) {
    std::mt19937 rng{std::random_device{}()};
    std::ostringstream out;
    out << prefix << std::hex << rng();
    return out.str();
}

bool contains(const std::string& text, const std::string& token) {
    return text.find(token) != std::string::npos;
}

int slot(const Json::Value& vector, const char* name) {
    return vector.get(name, 0).asInt();
}

bool dominates(const Json::Value& left, const Json::Value& right) {
    const int le = slot(left, "edge");
    const int lc = slot(left, "cloud");
    const int re = slot(right, "edge");
    const int rc = slot(right, "cloud");
    return le >= re && lc >= rc && (le > re || lc > rc);
}

}  // namespace

std::string classify_intent(const std::string& text) {
    if (contains(text, "胸痛") || contains(text, "呼吸困难") || contains(text, "喘不上气")) return "emergency";
    if (contains(text, "拍照") || contains(text, "皮肤") || contains(text, "皮疹")) return "skin_check";
    if ((contains(text, "提醒") || contains(text, "闹钟")) &&
        (contains(text, "点") || contains(text, "早上") || contains(text, "晚上") || contains(text, "中午"))) {
        return "reminder_set";
    }
    if (contains(text, "周报") || contains(text, "总结") || contains(text, "对比分析") || contains(text, "综合分析")) {
        return "health_report";
    }
    return "general_chat";
}

RouteDecision decide_route(const std::string& text, const std::string& intent,
                           int action_count, const std::string& network, bool has_media) {
    double score = 0.30;
    if (intent == "reminder_set" || intent == "emergency" || intent == "skin_check") score = 0.0;
    else if (intent == "health_report") score = 0.45;
    size_t chars = 0;
    for (size_t i = 0; i < text.size();) {
        const auto c = static_cast<unsigned char>(text[i]);
        const size_t width = c < 0x80 ? 1 : ((c & 0xE0) == 0xC0 ? 2 : ((c & 0xF0) == 0xE0 ? 3 : 4));
        i += width;
        ++chars;
    }
    const bool long80 = chars > 80;
    const bool long160 = chars > 160;
    const bool multi = action_count >= 2;
    const bool complex = contains(text, "总结") || contains(text, "周报") || contains(text, "对比分析") ||
                         contains(text, "综合分析") || contains(text, "详细解释") || contains(text, "为什么");
    const bool simple = contains(text, "提醒") || contains(text, "几点");
    const bool multihop = contains(text, "如果") || contains(text, "假如") || contains(text, "一方面");
    score += (long80 ? 0.20 : 0.0) + (long160 ? 0.15 : 0.0) + (multi ? 0.20 : 0.0) +
             (complex ? 0.35 : 0.0) - (simple ? 0.25 : 0.0) + (multihop ? 0.15 : 0.0);
    if (score < 0.0) score = 0.0;
    if (score > 1.0) score = 1.0;

    int privacy_score = 0;
    const bool media = has_media || text.find("/home/") != std::string::npos ||
                       text.find("/tmp/") != std::string::npos || text.find("data:image") != std::string::npos;
    if (media) privacy_score = 5;
    if (text.find("身份证") != std::string::npos || text.find("手机") != std::string::npos) privacy_score += 3;
    if (text.find("我叫") != std::string::npos || text.find("患者") != std::string::npos) privacy_score += 2;
    if (text.find("mg") != std::string::npos || text.find("毫克") != std::string::npos ||
        text.find("血压") != std::string::npos || text.find("血糖") != std::string::npos) privacy_score += 1;
    if (intent == "skin_check" || intent == "health_report") privacy_score += 1;
    std::string privacy = "low";
    if (media || privacy_score >= 5) privacy = "critical";
    else if (privacy_score >= 3) privacy = "high";
    else if (privacy_score >= 1) privacy = "medium";

    const bool weak = network == "weak" || network == "offline";
    const bool good = network == "good" || network == "excellent";
    RouteDecision decision;
    decision.score = score;
    decision.complexity = score < 0.35 ? "simple" : (score < 0.65 ? "medium" : "complex");
    decision.privacy = privacy;
    decision.network = network;
    decision.allow_cloud = good;
    decision.force_local = privacy == "critical" || weak ||
                           intent == "reminder_set" || intent == "emergency" || intent == "skin_check" ||
                           decision.complexity == "simple";
    if (privacy == "critical" || weak || decision.force_local) {
        decision.target = "local";
        decision.reason = privacy == "critical" ? "隐私关键，只接通本地大脑" :
                          (weak ? "网络不可用，强制本地" : "快环或简单意图本地闭环");
        decision.require_sanitize = false;
        return decision;
    }
    if (decision.complexity == "complex" && good) {
        decision.target = "cloud";
        decision.reason = "复杂咨询且网络可用，上云前经过隐私屏障";
        decision.require_sanitize = true;
        decision.force_local = false;
        return decision;
    }
    if (decision.complexity == "medium" && privacy == "low" && network == "excellent") {
        decision.target = "cloud";
        decision.reason = "中等复杂度、低隐私且优网，上云前经过隐私屏障";
        decision.require_sanitize = true;
        decision.force_local = false;
        return decision;
    }
    decision.target = "local";
    decision.reason = "默认端侧推理";
    return decision;
}

void remember_match(SanitizeResult& result, const std::string& placeholder, const std::string& original,
                    const char* kind, bool restorable) {
    if (original.empty()) return;
    Json::Value row;
    row["placeholder"] = placeholder;
    row["original"] = original;
    row["kind"] = kind;
    row["restorable"] = restorable;
    result.mappings.append(row);
    result.hits += 1;
}

void replace_recorded(std::string& text, const std::regex& pattern, const std::string& placeholder,
                      const char* kind, bool restorable, SanitizeResult& result) {
    bool found = false;
    for (std::sregex_iterator it(text.begin(), text.end(), pattern), end; it != end; ++it) {
        remember_match(result, placeholder, (*it).str(), kind, restorable);
        found = true;
    }
    if (found) text = std::regex_replace(text, pattern, placeholder);
}

SanitizeResult sanitize_for_cloud(const std::string& text) {
    SanitizeResult result;
    result.text = text;
    result.mappings = Json::arrayValue;
    const std::string markers[] = {"/home/", "/tmp/", "data:image", "file://"};
    for (const auto& marker : markers) {
        const auto pos = result.text.find(marker);
        if (pos == std::string::npos) continue;
        result.blocked_media = true;
        const auto end = result.text.find_first_of(" \n\"'", pos);
        const auto length = (end == std::string::npos ? result.text.size() : end) - pos;
        const auto original = result.text.substr(pos, length);
        result.text.replace(pos, length, "[媒体已留在端侧]");
        remember_match(result, "[媒体已留在端侧]", original, "media", false);
    }
    replace_recorded(result.text, std::regex("1[3-9][0-9]{9}"), "[手机号留在端侧]", "phone", false, result);
    const std::string name_mark = "我叫";
    const auto name_at = result.text.find(name_mark);
    if (name_at != std::string::npos) {
        auto cursor = name_at + name_mark.size();
        const auto begin = cursor;
        while (cursor < result.text.size()) {
            const auto byte = static_cast<unsigned char>(result.text[cursor]);
            if (byte == ',' || byte == ' ' || result.text.compare(cursor, 3, "，") == 0 ||
                result.text.compare(cursor, 3, "。") == 0) break;
            const size_t width = byte < 0x80 ? 1 : ((byte & 0xE0) == 0xC0 ? 2 : ((byte & 0xF0) == 0xE0 ? 3 : 4));
            if (cursor + width > result.text.size() || cursor - begin >= 12) break;
            cursor += width;
        }
        if (cursor > begin) {
            const auto original = result.text.substr(begin, cursor - begin);
            result.text.replace(begin, cursor - begin, "[姓名留在端侧]");
            remember_match(result, "[姓名留在端侧]", original, "name", true);
        }
    }
    replace_recorded(result.text, std::regex("身份证[0-9Xx]{0,18}"), "[身份留在端侧]", "id", false, result);
    replace_recorded(result.text, std::regex("血糖[^0-9]{0,6}[0-9]+(?:\\.[0-9]+)?\\s*(?:mmol|毫摩尔)?"),
                     "血糖（大致正常至偏高区间）", "glucose", true, result);
    replace_recorded(result.text, std::regex("血压[^0-9]{0,6}[0-9]{2,3}\\s*[~/／-]\\s*[0-9]{2,3}"),
                     "血压（按区间描述）", "blood_pressure", true, result);
    replace_recorded(result.text, std::regex("[0-9]+(?:\\.[0-9]+)?\\s*(?:mg|毫克)"),
                     "按说明书区间", "dose", true, result);
    return result;
}

Json::Value build_semantic(const std::string& intent, const std::string& user, const std::string& partial) {
    Json::Value checkpoint;
    checkpoint["intent"] = intent;
    checkpoint["topic"] = intent == "health_report" ? "健康报告解读" : intent;
    Json::Value entities(Json::arrayValue);
    std::smatch match;
    if (std::regex_search(user, match, std::regex("血压[^0-9]{0,8}([0-9]{2,3})"))) {
        const int value = std::stoi(match[1].str());
        entities.append(std::string("血压趋势:") + (value >= 140 ? "偏高" : (value < 90 ? "偏低" : "大致正常")));
    }
    if (std::regex_search(user, match, std::regex("血糖[^0-9]{0,8}([0-9]+(?:\\.[0-9]+)?)"))) {
        const double value = std::stod(match[1].str());
        entities.append(std::string("血糖趋势:") + (value >= 7.0 ? "偏高" : (value < 3.9 ? "偏低" : "大致正常")));
    }
    checkpoint["entities_generalized"] = entities;
    checkpoint["tool_summary"] = "无工具步骤";
    checkpoint["partial_summary"] = partial.size() > 100 ? partial.substr(partial.size() - 100) : partial;
    checkpoint["risk_flags"] = Json::arrayValue;
    for (const auto& word : {"胸痛", "呼吸困难", "昏迷"}) {
        if (user.find(word) != std::string::npos) checkpoint["risk_flags"].append(word);
    }
    return checkpoint;
}

CascadeGate assess_cascade(const std::string& answer, double confidence, const std::string& evidence) {
    CascadeGate gate;
    const bool absolute = answer.find("绝对安全") != std::string::npos ||
                          answer.find("百分之百") != std::string::npos ||
                          answer.find("包治") != std::string::npos;
    const bool medication = answer.find("停药") != std::string::npos || answer.find("加量") != std::string::npos ||
                            answer.find("减量") != std::string::npos || answer.find("换药") != std::string::npos;
    const bool unfinished = answer.empty() || (!answer.empty() && answer.back() == '?') ||
                            (answer.size() >= 3 && answer.compare(answer.size() - 3, 3, "\xEF\xBC\x9F") == 0);
    bool supported = true;
    const auto pattern = std::regex("([0-9]+(?:\\.[0-9]+)?)\\s*(mg|mmHg|mmol)");
    for (std::sregex_iterator it(answer.begin(), answer.end(), pattern), end; it != end; ++it) {
        if (evidence.find((*it).str()) == std::string::npos) supported = false;
    }
    gate.passed = confidence >= 0.6 && supported && !absolute && !medication && !unfinished;
    if (gate.passed) gate.reason = "local_accepted";
    else if (confidence < 0.6) gate.reason = "low_confidence";
    else if (!supported) gate.reason = "evidence_gap";
    else if (absolute || medication) gate.reason = "compliance";
    else gate.reason = "incomplete";
    return gate;
}

std::string power_decision(double idle_sec) {
    if (idle_sec >= 600.0) return "stop_local_brain_cloud_first_lower_monitor";
    return "active";
}

std::string sha256_prefix16(const std::string& text) {
    if (text.empty()) return {};
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int length = 0;
    EVP_Digest(text.data(), text.size(), digest, &length, EVP_sha256(), nullptr);
    std::ostringstream out;
    out << std::hex << std::setfill('0');
    for (unsigned int i = 0; i < 8 && i < length; ++i) out << std::setw(2) << static_cast<int>(digest[i]);
    return out.str();
}

ContinuityStore::ContinuityStore(std::string root, double lease_ttl_sec)
    : root_(std::move(root)), lease_ttl_(lease_ttl_sec) {
    fs::create_directories(root_);
    state_["vector"]["edge"] = 0;
    state_["vector"]["cloud"] = 0;
    state_["events"] = Json::arrayValue;
    replay();
}

bool ContinuityStore::lease_unexpired() const {
    const auto& lease = state_["lease"];
    return lease.isObject() && lease.get("expires_at", 0.0).asDouble() > now_sec();
}

void ContinuityStore::append_wal(const std::string& type, const Json::Value& payload, const std::string& who) {
    if (state_.get("replay_error", "").asString().size() > 0) return;
    const char* slot_name = who == "cloud" ? "cloud" : "edge";
    state_["vector"][slot_name] = state_["vector"].get(slot_name, 0).asInt() + 1;
    Json::Value event;
    event["type"] = type;
    event["who"] = who;
    event["at"] = now_iso();
    event["seq"] = state_["vector"];
    event["payload"] = payload;
    state_["events"].append(event);
    Json::StreamWriterBuilder builder;
    builder["indentation"] = "";
    const auto line = Json::writeString(builder, event) + "\n";
    const auto path = (fs::path(root_) / "continuity_wal.jsonl").string();
#ifndef _WIN32
    const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) {
        const auto wrote = ::write(fd, line.data(), line.size());
        if (wrote == static_cast<ssize_t>(line.size())) ::fsync(fd);
        ::close(fd);
    }
#else
    std::ofstream wal(path, std::ios::app);
    wal << line;
    wal.flush();
#endif
}

void ContinuityStore::replay() {
    std::ifstream input(fs::path(root_) / "continuity_wal.jsonl");
    if (!input) return;
    std::string line;
    int applied = 0;
    while (std::getline(input, line)) {
        if (line.empty()) continue;
        Json::Value event;
        Json::CharReaderBuilder builder;
        std::string errors;
        std::istringstream stream(line);
        if (!Json::parseFromStream(builder, stream, &event, &errors) ||
            !event.isMember("type") || !event["seq"].isObject()) {
            state_["replay_error"] = "truncated_or_invalid_wal";
            break;
        }
        state_["events"].append(event);
        state_["vector"] = event["seq"];
        const auto type = event["type"].asString();
        const auto& payload = event["payload"];
        if (type == "begin" && payload["task"].isObject()) {
            state_["task"] = payload["task"];
            state_["lease"] = payload["lease"];
        } else if (type == "complete" && state_.isMember("task")) {
            state_["task"]["status"] = "complete";
            state_["task"]["saga_phase"] = "complete";
            state_["lease"]["expires_at"] = 0.0;
        } else if (type == "compensate" && state_.isMember("task")) {
            state_["task"]["target"] = "local";
            state_["task"]["compensated"] = true;
            state_["task"]["saga_phase"] = "compensate";
            state_["task"]["checkpoint"] = payload["checkpoint"];
            state_["lease"] = payload["lease"];
        } else if (type == "checkpoint" && payload.isMember("id") && state_.isMember("task")) {
            state_["task"]["projection"] = payload;
        } else if (type == "partial" && state_.isMember("task")) {
            if (payload.isMember("partial")) state_["task"]["partial"] = payload["partial"];
            if (payload.isMember("accepted_hash") && state_["task"]["projection"].isObject()) {
                state_["task"]["projection"]["accepted_hash"] = payload["accepted_hash"];
            }
        } else if (type == "heartbeat" && payload.isObject()) {
            state_["device"] = payload;
        } else if (type == "power" && payload.isMember("decision")) {
            state_["power"] = payload["decision"];
        }
        ++applied;
    }
    state_["restored_events"] = applied;
}

void ContinuityStore::snapshot() const {
    const auto path = fs::path(root_) / "continuity_state.json";
    const auto temp = fs::path(root_) / "continuity_state.json.tmp";
    std::ofstream out(temp);
    out << Json::writeString(Json::StreamWriterBuilder(), state_);
    out.close();
    fs::rename(temp, path);
}

std::string ContinuityStore::begin_task(const std::string& user_text, const std::string& intent,
                                        const RouteDecision& route) {
    std::lock_guard<std::mutex> lock(mutex_);
    Json::Value task;
    task["task_id"] = short_id("task-");
    task["user_text"] = user_text;
    task["intent"] = intent;
    task["target"] = route.target;
    task["reason"] = route.reason;
    task["privacy"] = route.privacy;
    task["complexity"] = route.score;
    task["partial"] = "";
    task["semantic_checkpoint"] = build_semantic(intent, user_text, "");
    task["saga_phase"] = "routed";
    task["called_brain"] = route.target == "cloud" || intent == "general_chat" || intent == "health_report";
    if (intent == "reminder_set" || intent == "emergency" || intent == "skin_check") task["called_brain"] = false;
    const std::string holder = route.target == "cloud" ? "cloud" : "edge";
    if (lease_unexpired() && state_["lease"].get("holder", "").asString() == "edge" && holder == "cloud") {
        task["lease_rejected"] = "cloud_cannot_preempt_edge";
        task["target"] = "local";
        task["called_brain"] = true;
    }
    Json::Value lease;
    lease["holder"] = task.get("target", route.target).asString() == "cloud" ? "cloud" : "edge";
    lease["task_id"] = task["task_id"];
    lease["expires_at"] = now_sec() + lease_ttl_;
    Json::Value payload;
    payload["task"] = task;
    payload["lease"] = lease;
    append_wal("begin", payload, "edge");
    if (lease["holder"].asString() == "cloud") {
        Json::Value projection;
        projection["id"] = short_id("proj-");
        projection["raw_offset"] = 0;
        projection["raw_hash"] = sha256_prefix16("");
        projection["vector"] = state_["vector"];
        task["projection"] = projection;
        append_wal("checkpoint", projection, "edge");
    }
    state_["task"] = task;
    state_["lease"] = lease;
    snapshot();
    return task["task_id"].asString();
}

void ContinuityStore::compensate(const std::string& reason) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!state_.isMember("task")) return;
    auto& task = state_["task"];
    const auto partial = task.get("partial", "").asString();
    Json::Value checkpoint;
    checkpoint["offset"] = static_cast<int>(partial.size());
    checkpoint["hash"] = sha256_prefix16(partial);
    checkpoint["reason"] = reason;
    append_wal("checkpoint", checkpoint, "edge");
    Json::Value hop;
    hop["from"] = task.get("target", "");
    hop["to"] = "local";
    hop["reason"] = reason;
    Json::Value lease;
    lease["holder"] = "edge";
    lease["task_id"] = task["task_id"];
    lease["expires_at"] = now_sec() + lease_ttl_;
    Json::Value payload;
    payload["hop"] = hop;
    payload["lease"] = lease;
    payload["checkpoint"] = checkpoint;
    append_wal("compensate", payload, "edge");
    task["target"] = "local";
    task["compensated"] = true;
    task["saga_phase"] = "compensate";
    task["checkpoint"] = checkpoint;
    state_["lease"] = lease;
    snapshot();
}

Json::Value ContinuityStore::reject_or_accept(const Json::Value& delta) {
    std::lock_guard<std::mutex> lock(mutex_);
    Json::Value result;
    result["merged"] = false;
    if (!state_.isMember("task")) {
        result["reason"] = "no_active_task";
        return result;
    }
    const auto& task = state_["task"];
    if (delta.get("task_id", "").asString() != task.get("task_id", "").asString()) {
        result["reason"] = "task_mismatch";
        return result;
    }
    const auto continuation = delta.get("continuation", "").asString();
    if (sha256_prefix16(continuation) != delta.get("continuation_hash", "").asString()) {
        result["reason"] = "continuation_hash_mismatch";
        append_wal("merge_reject", result, "edge");
        snapshot();
        return result;
    }
    if (task.get("projection", Json::objectValue).get("id", "").asString() != delta.get("projection_id", "").asString()) {
        result["reason"] = "projection_mismatch";
        append_wal("merge_reject", result, "edge");
        snapshot();
        return result;
    }
    if (state_["lease"].get("holder", "").asString() != "cloud" || task.get("target", "").asString() != "cloud") {
        result["reason"] = "cloud_lease_released";
        append_wal("merge_reject", result, "edge");
        snapshot();
        return result;
    }
    if (!dominates(delta["vector"], task["projection"]["vector"])) {
        result["reason"] = "stale_projection_vector";
        append_wal("merge_reject", result, "edge");
        snapshot();
        return result;
    }
    const auto accepted = task["projection"].get("accepted_hash", "").asString();
    if (!accepted.empty()) {
        result["merged"] = accepted == delta.get("continuation_hash", "").asString();
        result["reason"] = result["merged"].asBool() ? "already_merged" : "projection_already_used";
        return result;
    }
    result["merged"] = true;
    result["reason"] = "projection_continuation";
    state_["task"]["partial"] = state_["task"].get("partial", "").asString() + continuation;
    state_["task"]["projection"]["accepted_hash"] = delta.get("continuation_hash", "");
    result["partial"] = state_["task"]["partial"];
    result["accepted_hash"] = state_["task"]["projection"]["accepted_hash"];
    append_wal("partial", result, "cloud");
    snapshot();
    return result;
}

void ContinuityStore::complete(const std::string& response) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!state_.isMember("task")) return;
    Json::Value payload;
    payload["task_id"] = state_["task"]["task_id"];
    payload["response"] = response;
    append_wal("complete", payload, "edge");
    state_["lease"]["expires_at"] = 0.0;
    state_["task"]["status"] = "complete";
    state_["task"]["saga_phase"] = "complete";
    snapshot();
}

void ContinuityStore::note(const std::string& type, const std::string& detail) {
    std::lock_guard<std::mutex> lock(mutex_);
    Json::Value payload;
    payload["detail"] = detail;
    if (state_.isMember("task")) {
        payload["task_id"] = state_["task"]["task_id"];
        state_["task"][type] = detail;
    }
    append_wal(type, payload, "edge");
    snapshot();
}

void ContinuityStore::remember_placeholders(const Json::Value& mappings) {
    std::lock_guard<std::mutex> lock(mutex_);
    placeholders_ = mappings.isArray() ? mappings : Json::arrayValue;
    Json::Value document;
    document["device_only"] = true;
    document["mappings"] = placeholders_;
    std::ofstream output(fs::path(root_) / "placeholder_map.json", std::ios::trunc);
    output << Json::writeString(Json::StreamWriterBuilder(), document) << "\n";
    output.flush();
}

std::string ContinuityStore::restore_placeholders(const std::string& text) const {
    std::lock_guard<std::mutex> lock(mutex_);
    std::string restored = text;
    for (const auto& row : placeholders_) {
        if (!row.isObject() || !row.get("restorable", false).asBool()) continue;
        const auto placeholder = row.get("placeholder", "").asString();
        const auto original = row.get("original", "").asString();
        if (placeholder.empty() || original.empty()) continue;
        const auto pos = restored.find(placeholder);
        if (pos != std::string::npos) restored.replace(pos, placeholder.size(), original);
    }
    return restored;
}

void ContinuityStore::register_device(const std::string& id, const std::string& type, const std::string& scene) {
    std::lock_guard<std::mutex> lock(mutex_);
    state_["device"]["id"] = id;
    state_["device"]["type"] = type;
    state_["device"]["scene"] = scene;
    state_["device"]["heartbeat"] = now_iso();
    state_["device"]["capabilities"] = Json::arrayValue;
    state_["device"]["capabilities"].append("voice");
    state_["device"]["capabilities"].append("display_card");
    Json::Value payload = state_["device"];
    append_wal("device", payload, "edge");
    snapshot();
}

void ContinuityStore::heartbeat() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!state_.isMember("device")) return;
    state_["device"]["heartbeat"] = now_iso();
    Json::Value payload = state_["device"];
    append_wal("heartbeat", payload, "edge");
    snapshot();
}

void ContinuityStore::consider_power(double idle_sec) {
    std::lock_guard<std::mutex> lock(mutex_);
    const auto decision = power_decision(idle_sec);
    state_["power"] = decision;
    Json::Value payload;
    payload["idle_sec"] = idle_sec;
    payload["decision"] = decision;
    append_wal("power", payload, "edge");
    snapshot();
}

std::string ContinuityStore::resume_suffix() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return resume_suffix_locked();
}

std::string ContinuityStore::resume_suffix_locked() const {
    if (!state_.isMember("task")) return {};
    const auto& task = state_["task"];
    const auto& checkpoint = task["checkpoint"];
    std::ostringstream out;
    out << "【端云任务续接】task_id=" << task.get("task_id", "").asString()
        << " offset=" << checkpoint.get("offset", 0).asInt()
        << " hash=" << checkpoint.get("hash", "").asString()
        << "。从该偏移继续，不要重复已生成内容。";
    const auto partial = task.get("partial", "").asString();
    if (!partial.empty()) out << "已生成：" << partial.substr(0, 200);
    const auto& semantic = task["semantic_checkpoint"]["entities_generalized"];
    if (semantic.isArray()) {
        for (const auto& entity : semantic) out << " " << entity.asString();
    }
    return out.str();
}

Json::Value ContinuityStore::trace() const {
    std::lock_guard<std::mutex> lock(mutex_);
    Json::Value out = state_.isMember("task") ? state_["task"] : Json::Value(Json::objectValue);
    out["vector"] = state_["vector"];
    out["lease_holder"] = state_["lease"].get("holder", "");
    if (state_.isMember("device")) out["device"] = state_["device"];
    out["restored_events"] = state_.get("restored_events", 0);
    out["replay_error"] = state_.get("replay_error", "");
    if (state_.isMember("power")) out["power"] = state_["power"];
    Json::Value types = Json::arrayValue;
    for (const auto& event : state_["events"]) types.append(event.get("type", ""));
    out["event_types"] = types;
    out["restored_events"] = state_.get("restored_events", 0);
    if (state_.isMember("task") && state_["task"].isMember("checkpoint")) out["resume_suffix"] = resume_suffix_locked();
    return out;
}

}  // namespace med_agent_cpp
