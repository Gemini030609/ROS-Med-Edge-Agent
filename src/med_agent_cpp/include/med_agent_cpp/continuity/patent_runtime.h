#pragma once

#include <jsoncpp/json/json.h>

#include <mutex>
#include <string>

namespace med_agent_cpp {

struct RouteDecision {
    std::string target = "local";
    std::string reason;
    std::string complexity = "simple";
    double score = 0.0;
    std::string privacy = "low";
    std::string network = "good";
    bool require_sanitize = false;
    bool allow_cloud = false;
    bool force_local = true;
};

struct SanitizeResult {
    std::string text;
    int hits = 0;
    bool blocked_media = false;
    // Device-only placeholder to original text. Contact values stay unrestorable.
    Json::Value mappings = Json::arrayValue;
};

struct CascadeGate {
    bool passed = false;
    std::string reason;
};

std::string classify_intent(const std::string& text);
RouteDecision decide_route(const std::string& text, const std::string& intent,
                           int action_count, const std::string& network, bool has_media);
SanitizeResult sanitize_for_cloud(const std::string& text);
CascadeGate assess_cascade(const std::string& answer, double confidence, const std::string& evidence);
std::string power_decision(double idle_sec);
std::string sha256_prefix16(const std::string& text);

// Append-only task log used by the C++ agent: route, lease, checkpoint,
// rejected cloud continuation, and local resume after a broken handoff.
class ContinuityStore {
public:
    explicit ContinuityStore(std::string root, double lease_ttl_sec = 12.0);

    std::string begin_task(const std::string& user_text, const std::string& intent,
                           const RouteDecision& route);
    void compensate(const std::string& reason);
    Json::Value reject_or_accept(const Json::Value& delta);
    void complete(const std::string& response);
    void note(const std::string& type, const std::string& detail);
    void remember_placeholders(const Json::Value& mappings);
    std::string restore_placeholders(const std::string& text) const;
    void register_device(const std::string& id, const std::string& type, const std::string& scene);
    void heartbeat();
    void consider_power(double idle_sec);
    std::string resume_suffix() const;
    Json::Value trace() const;

private:
    bool lease_unexpired() const;
    void append_wal(const std::string& type, const Json::Value& payload, const std::string& who);
    void snapshot() const;
    void replay();
    std::string resume_suffix_locked() const;

    std::string root_;
    double lease_ttl_;
    Json::Value state_;
    Json::Value placeholders_ = Json::arrayValue;
    mutable std::mutex mutex_;
};

}  // namespace med_agent_cpp
