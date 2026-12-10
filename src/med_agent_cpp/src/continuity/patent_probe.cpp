#include "med_agent_cpp/continuity/patent_runtime.h"

#include <iostream>
#include <string>
#include <vector>

namespace {

int fails = 0;

void expect(bool ok, const std::string& name) {
    std::cout << (ok ? "pass " : "fail ") << name << "\n";
    if (!ok) ++fails;
}

}  // namespace

int main() {
    const auto raw = "我叫张三，手机号13812345678，血糖6.2mmol，血压140/90，服用氨氯地平5mg，图片/tmp/skin.png";
    const auto clean = med_agent_cpp::sanitize_for_cloud(raw);
    expect(clean.blocked_media, "media_blocked");
    expect(clean.text.find("张三") == std::string::npos, "name_stays_local");
    expect(clean.text.find("13812345678") == std::string::npos, "phone_stays_local");
    expect(clean.text.find("6.2") == std::string::npos, "glucose_exact_removed");
    expect(clean.text.find("140/90") == std::string::npos, "bp_exact_removed");
    expect(clean.text.find("5mg") == std::string::npos, "dose_exact_removed");
    expect(clean.text.find("区间") != std::string::npos, "interval_kept");
    expect(clean.text.find("/tmp/") == std::string::npos, "path_removed");
    bool mapped_phone = false;
    bool mapped_name = false;
    for (const auto& row : clean.mappings) {
        const auto original = row.get("original", "").asString();
        if (original.find("13812345678") != std::string::npos) mapped_phone = true;
        if (original == "张三") mapped_name = true;
    }
    expect(mapped_phone && mapped_name, "placeholder_map_keeps_originals");
    med_agent_cpp::ContinuityStore map_store("/tmp/patent-placeholder-map", 12.0);
    map_store.remember_placeholders(clean.mappings);
    const auto restored_name = map_store.restore_placeholders("用户[姓名留在端侧]");
    const auto restored_phone = map_store.restore_placeholders("联系[手机号留在端侧]");
    expect(restored_name.find("张三") != std::string::npos, "name_restored_locally");
    expect(restored_phone.find("13812345678") == std::string::npos, "phone_not_restored");

    med_agent_cpp::RouteDecision route;
    route.target = "cloud";
    route.reason = "复杂咨询且网络可用，上云前经过隐私屏障";
    route.privacy = "medium";
    route.score = 0.8;
    route.allow_cloud = true;
    med_agent_cpp::ContinuityStore store("/tmp/patent-continuity-probe", 12.0);
    store.register_device("jetson-orin-nano", "edge_voice", "home_care");
    store.consider_power(600);
    const auto id = store.begin_task("请总结血压140/90", "health_report", route);
    const auto trace = store.trace();
    const auto entities = trace["semantic_checkpoint"]["entities_generalized"];
    bool high = false;
    for (const auto& entity : entities) high = high || entity.asString() == "血压趋势:偏高";
    expect(high, "semantic_bp_high");
    expect(trace["device"]["id"].asString() == "jetson-orin-nano", "device_registered");
    expect(trace["device"]["heartbeat"].asString().size() > 8, "heartbeat");
    expect(trace["power"].asString() == "stop_local_brain_cloud_first_lower_monitor", "power_deep_idle");

    med_agent_cpp::ContinuityStore merge_store("/tmp/patent-continuity-merge2", 12.0);
    const auto merge_id = merge_store.begin_task("请总结血压140/90", "health_report", route);
    const auto before = merge_store.trace();
    Json::Value good;
    good["task_id"] = merge_id;
    good["projection_id"] = before["projection"]["id"];
    good["continuation"] = "，建议复测。";
    good["continuation_hash"] = med_agent_cpp::sha256_prefix16("，建议复测。");
    good["vector"]["edge"] = before["projection"]["vector"].get("edge", 0).asInt();
    good["vector"]["cloud"] = before["projection"]["vector"].get("cloud", 0).asInt() + 1;
    const auto merged = merge_store.reject_or_accept(good);
    const auto after = merge_store.trace();
    expect(merged["reason"].asString() == "projection_continuation", "causal_merge");
    expect(after.get("partial", "").asString().find("建议复测") != std::string::npos, "partial_appended");
    expect(after["vector"].get("cloud", 0).asInt() > before["vector"].get("cloud", 0).asInt(), "cloud_slot_advanced");
    const auto again = merge_store.reject_or_accept(good);
    expect(again["reason"].asString() == "already_merged", "merge_not_duplicated");
    expect(merge_store.trace().get("partial", "").asString() == after.get("partial", "").asString(), "partial_unchanged");
    med_agent_cpp::ContinuityStore restored("/tmp/patent-continuity-merge2");
    const auto restored_trace = restored.trace();
    expect(restored_trace.get("partial", "").asString().find("建议复测") != std::string::npos, "restart_restores_partial");
    bool restored_high = false;
    for (const auto& entity : restored_trace["semantic_checkpoint"]["entities_generalized"]) {
        restored_high = restored_high || entity.asString() == "血压趋势:偏高";
    }
    expect(restored_high, "restart_restores_semantic");

    Json::Value bad;
    bad["task_id"] = id;
    bad["projection_id"] = trace["projection"]["id"];
    bad["continuation"] = "云端续写";
    bad["continuation_hash"] = "0000000000000000";
    bad["vector"]["edge"] = 1;
    bad["vector"]["cloud"] = 9;
    expect(store.reject_or_accept(bad)["reason"].asString() == "continuation_hash_mismatch", "hash_reject");
    store.compensate("云端租约内没有返回");
    bad["continuation_hash"] = med_agent_cpp::sha256_prefix16("云端续写");
    expect(store.reject_or_accept(bad)["reason"].asString() == "cloud_lease_released", "cloud_cannot_resume");
    expect(store.trace().get("saga_phase", "").asString() == "compensate", "phase_compensate");
    store.complete("续接完成");
    expect(store.trace().get("saga_phase", "").asString() == "complete", "phase_complete");
    bool two_phase = false;
    for (const auto& type : store.trace()["event_types"]) {
        const auto name = type.asString();
        if (name == "prepare" || name == "commit") two_phase = true;
    }
    expect(!two_phase, "no_two_phase_commit");
    expect(store.resume_suffix().find("血压趋势:偏高") != std::string::npos, "resume_has_semantic");

    const auto accepted = med_agent_cpp::assess_cascade("建议复测血压。", 0.9, "建议复测血压。");
    const auto blocked = med_agent_cpp::assess_cascade("这个方案绝对安全，可以停药。", 0.95, "");
    const auto low = med_agent_cpp::assess_cascade("资料不足。", 0.4, "");
    expect(accepted.passed, "cascade_accept");
    expect(!blocked.passed && blocked.reason == "compliance", "cascade_compliance");
    expect(!low.passed && low.reason == "low_confidence", "cascade_low_confidence");
    expect(med_agent_cpp::power_decision(10) == "active", "power_active");

    std::cout << (fails ? "FAILED " : "PASSED ") << fails << "\n";
    return fails ? 1 : 0;
}
