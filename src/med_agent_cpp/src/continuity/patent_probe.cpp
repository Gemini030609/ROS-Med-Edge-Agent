#include "med_agent_cpp/continuity/patent_runtime.h"

#include <chrono>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

namespace {

int fails = 0;

void expect(bool ok, const std::string& name) {
    std::cout << (ok ? "pass " : "fail ") << name << "\n";
    if (!ok) ++fails;
}

}  // namespace

int main() {
    for (const char* dir : {"/tmp/patent-placeholder-map", "/tmp/patent-continuity-probe",
                            "/tmp/patent-continuity-merge2", "/tmp/patent-semantic-tools",
                            "/tmp/patent-lease-expire", "/tmp/patent-vector-max",
                            "/tmp/patent-shard-order"}) {
        std::filesystem::remove_all(dir);
    }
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
    const auto partial = med_agent_cpp::assess_cascade("布洛芬 600mg。", 0.9, "布洛芬 400mg");
    const auto enough = med_agent_cpp::assess_cascade("400mg，2次，3日。", 0.9, "400mg 2次 3日 5片");
    const auto normalized = med_agent_cpp::assess_cascade("服用 400毫克。", 0.9, "剂量 400mg");
    const auto cure = med_agent_cpp::assess_cascade("这个方法一定能治好。", 0.95, "");
    expect(!partial.passed && partial.reason == "evidence_gap" && partial.support_ratio < 0.8, "cascade_evidence_ratio");
    expect(enough.passed, "cascade_support_threshold");
    expect(normalized.passed, "cascade_unit_normalized");
    expect(!cure.passed && cure.reason == "compliance", "cascade_absolute_phrase");
    const auto negated = med_agent_cpp::assess_cascade("不建议停药，按原方案继续。", 0.95, "");
    const auto asked = med_agent_cpp::assess_cascade("要不要停药？", 0.95, "");
    expect(negated.passed, "negated_medication_not_directive");
    expect(!asked.passed && asked.reason == "incomplete", "question_restatement_not_directive");
    expect(med_agent_cpp::power_decision(10) == "active", "power_active");
    med_agent_cpp::RouteDecision local_tool;
    local_tool.target = "local";
    local_tool.force_local = true;
    med_agent_cpp::ContinuityStore tools("/tmp/patent-semantic-tools", 12.0);
    tools.begin_task("我胸痛", "emergency", local_tool);
    const auto emergency = tools.trace()["semantic_checkpoint"];
    expect(emergency.get("tool_summary", "").asString() == "紧急引导工具已闭环", "semantic_tool_emergency");
    expect(emergency["risk_flags"].size() == 1 && emergency["risk_flags"][0].asString() == "胸痛", "semantic_risk_emergency");
    tools.begin_task("记录血压140/90", "vital_record", local_tool);
    const auto vital = tools.trace()["semantic_checkpoint"];
    expect(vital.get("tool_summary", "").asString() == "体征记录工具已闭环", "semantic_tool_vital");
    expect(vital["entities_generalized"][0].asString() == "血压趋势:偏高", "semantic_vital_entity");
    const auto before_edge = tools.trace()["vector"]["edge"].asInt();
    tools.append_generation("已生成片段", false);
    const auto generated = tools.trace();
    expect(generated.get("partial", "").asString() == "已生成片段", "generation_partial");
    expect(generated["vector"]["edge"].asInt() == before_edge + 1, "generation_vector");
    expect(generated["checkpoint"]["hash"].asString() == med_agent_cpp::sha256_prefix16("已生成片段"), "generation_hash");
    std::filesystem::remove("/tmp/patent-semantic-tools/generation_full.txt");
    med_agent_cpp::ContinuityStore reloaded("/tmp/patent-semantic-tools", 12.0);
    expect(reloaded.trace().get("partial", "").asString() == "已生成片段", "generation_restored");
    std::ifstream full_text("/tmp/patent-semantic-tools/generation_full.txt");
    std::string stored((std::istreambuf_iterator<char>(full_text)), std::istreambuf_iterator<char>());
    expect(stored == "已生成片段", "generation_full_saved");

    med_agent_cpp::RouteDecision cloud_route;
    cloud_route.target = "cloud";
    cloud_route.allow_cloud = true;
    med_agent_cpp::ContinuityStore expiring("/tmp/patent-lease-expire", 0.2);
    expiring.begin_task("请详细解释为什么血压140/90需要结合睡眠一起看。", "general_chat", cloud_route);
    std::this_thread::sleep_for(std::chrono::milliseconds(400));
    const auto expired = expiring.trace();
    Json::Value late;
    late["task_id"] = expired["task_id"];
    late["projection_id"] = expired["projection"]["id"];
    late["continuation"] = "迟到的云端全文";
    late["continuation_hash"] = med_agent_cpp::sha256_prefix16("迟到的云端全文");
    late["vector"] = expired["vector"];
    expect(!expiring.cloud_lease_active(), "lease_inactive");
    expect(expiring.reject_or_accept(late)["reason"].asString() == "lease_expired", "lease_expired_rejects");
    expect(expiring.trace().get("partial", "").asString().find("迟到") == std::string::npos, "late_not_appended");

    med_agent_cpp::ContinuityStore clocks("/tmp/patent-vector-max", 12.0);
    const auto clock_id = clocks.begin_task("请总结血压140/90", "health_report", route);
    const auto anchor = clocks.trace();
    Json::Value concurrent;
    concurrent["task_id"] = clock_id;
    concurrent["projection_id"] = anchor["projection"]["id"];
    concurrent["continuation"] = "并发增量";
    concurrent["continuation_hash"] = med_agent_cpp::sha256_prefix16("并发增量");
    concurrent["vector"]["edge"] = anchor["projection"]["vector"].get("edge", 0).asInt() - 1;
    concurrent["vector"]["cloud"] = anchor["projection"]["vector"].get("cloud", 0).asInt() + 4;
    expect(clocks.reject_or_accept(concurrent)["reason"].asString() == "stale_projection_vector", "concurrent_vector_rejected");
    expect(clocks.trace().get("partial", "").asString().find("并发增量") == std::string::npos, "concurrent_not_appended");
    const auto ahead = clocks.trace();
    Json::Value clock_delta;
    clock_delta["task_id"] = clock_id;
    clock_delta["projection_id"] = ahead["projection"]["id"];
    clock_delta["continuation"] = "云端槽位超前的续写";
    clock_delta["continuation_hash"] = med_agent_cpp::sha256_prefix16("云端槽位超前的续写");
    clock_delta["vector"]["edge"] = ahead["vector"].get("edge", 0).asInt() + 4;
    clock_delta["vector"]["cloud"] = 7;
    const auto clock_merged = clocks.reject_or_accept(clock_delta);
    const auto clock_after = clocks.trace();
    expect(clock_merged["reason"].asString() == "projection_continuation", "ahead_vector_merged");
    expect(clock_after["vector"].get("edge", 0).asInt() == clock_delta["vector"]["edge"].asInt(), "merged_edge_takes_max");
    expect(clock_after["vector"].get("cloud", 0).asInt() >= 7, "merged_cloud_takes_max");
    expect(clock_after.get("partial", "").asString().find("云端槽位超前") != std::string::npos, "ahead_text_appended");

    med_agent_cpp::ContinuityStore shards("/tmp/patent-shard-order", 12.0);
    const auto shard_id = shards.begin_task("请总结血压140/90", "health_report", route);
    const auto shard_anchor = shards.trace();
    Json::Value first_piece;
    first_piece["task_id"] = shard_id;
    first_piece["projection_id"] = shard_anchor["projection"]["id"];
    first_piece["continuation"] = "甲";
    first_piece["continuation_hash"] = med_agent_cpp::sha256_prefix16("甲");
    first_piece["vector"]["edge"] = shard_anchor["projection"]["vector"].get("edge", 0).asInt();
    first_piece["vector"]["cloud"] = shard_anchor["projection"]["vector"].get("cloud", 0).asInt() + 1;
    expect(shards.reject_or_accept(first_piece)["reason"].asString() == "projection_continuation", "first_fragment_merged");
    const auto after_first = shards.trace();
    Json::Value fragment_only;
    fragment_only["task_id"] = shard_id;
    fragment_only["projection_id"] = shard_anchor["projection"]["id"];
    fragment_only["continuation"] = "乙";
    fragment_only["continuation_hash"] = med_agent_cpp::sha256_prefix16("乙");
    fragment_only["vector"]["edge"] = after_first["vector"].get("edge", 0).asInt();
    fragment_only["vector"]["cloud"] = after_first["vector"].get("cloud", 0).asInt() + 1;
    expect(shards.reject_or_accept(fragment_only)["reason"].asString() == "continuation_hash_mismatch", "fragment_hash_rejected");
    expect(shards.trace().get("partial", "").asString() == "甲", "partial_stays_first_fragment");
    Json::Value second_piece;
    second_piece["task_id"] = shard_id;
    second_piece["projection_id"] = shard_anchor["projection"]["id"];
    second_piece["continuation"] = "乙";
    second_piece["continuation_hash"] = med_agent_cpp::sha256_prefix16("甲乙");
    second_piece["vector"] = fragment_only["vector"];
    expect(shards.reject_or_accept(second_piece)["reason"].asString() == "projection_continuation", "second_fragment_merged");
    const auto after_second = shards.trace();
    expect(after_second.get("partial", "").asString() == "甲乙", "fragments_appended_in_order");
    expect(after_second["fragments"].size() == 2, "fragment_log_keeps_both");
    Json::Value behind;
    behind["task_id"] = shard_id;
    behind["projection_id"] = shard_anchor["projection"]["id"];
    behind["continuation"] = "丙";
    behind["continuation_hash"] = med_agent_cpp::sha256_prefix16("甲乙丙");
    behind["vector"] = second_piece["vector"];
    expect(shards.reject_or_accept(behind)["reason"].asString() == "stale_fragment_vector", "older_fragment_rejected");
    expect(shards.trace().get("partial", "").asString() == "甲乙", "rejected_fragment_not_appended");
    const auto shard_checkpoint = shards.trace()["checkpoint"];
    expect(shard_checkpoint["offset"].asInt() == static_cast<int>(std::string("甲乙").size()), "checkpoint_offset_follows_fragments");
    expect(shard_checkpoint["hash"].asString() == med_agent_cpp::sha256_prefix16("甲乙"), "checkpoint_hash_follows_fragments");
    std::filesystem::remove("/tmp/patent-shard-order/generation_full.txt");
    med_agent_cpp::ContinuityStore shard_reloaded("/tmp/patent-shard-order", 12.0);
    const auto shard_again = shard_reloaded.trace();
    expect(shard_again.get("partial", "").asString() == "甲乙", "replay_merged_partial");
    expect(shard_again["checkpoint"]["offset"].asInt() == static_cast<int>(std::string("甲乙").size()), "replay_checkpoint_offset");
    expect(shard_again["checkpoint"]["hash"].asString() == med_agent_cpp::sha256_prefix16("甲乙"), "replay_checkpoint_hash");
    std::ifstream shard_full("/tmp/patent-shard-order/generation_full.txt");
    std::string shard_stored((std::istreambuf_iterator<char>(shard_full)), std::istreambuf_iterator<char>());
    expect(shard_stored == "甲乙", "replay_rewrites_full_text");

    const auto session_dir = "/tmp/patent-session-replay-" +
        std::to_string(std::chrono::system_clock::now().time_since_epoch().count());
    med_agent_cpp::RouteDecision session_route;
    session_route.target = "local";
    med_agent_cpp::ContinuityStore session_first(session_dir, 12.0);
    session_first.set_session("sess-asr-77");
    session_first.begin_task("帮我看看", "general_chat", session_route);
    expect(session_first.trace().get("session_id", "").asString() == "sess-asr-77", "task_keeps_session");
    med_agent_cpp::ContinuityStore session_reloaded(session_dir, 12.0);
    session_reloaded.begin_task("下一句", "general_chat", session_route);
    expect(session_reloaded.trace().get("session_id", "").asString() == "sess-asr-77", "replay_keeps_session");

    const auto map_dir = "/tmp/patent-placeholder-reload-" +
        std::to_string(std::chrono::system_clock::now().time_since_epoch().count());
    const auto named = med_agent_cpp::sanitize_for_cloud("我叫张三，手机13812345678");
    med_agent_cpp::ContinuityStore map_first(map_dir, 12.0);
    map_first.remember_placeholders(named.mappings);
    expect(map_first.restore_placeholders("你好[姓名留在端侧]").find("张三") != std::string::npos, "name_restores");
    expect(map_first.restore_placeholders("电话[手机号留在端侧]").find("13812345678") == std::string::npos, "phone_stays_masked");
    med_agent_cpp::ContinuityStore map_second(map_dir, 12.0);
    expect(map_second.restore_placeholders("你好[姓名留在端侧]").find("张三") != std::string::npos, "placeholder_map_reloads");
    expect(map_second.restore_placeholders("电话[手机号留在端侧]").find("13812345678") == std::string::npos, "reloaded_phone_stays_masked");

    std::cout << (fails ? "FAILED " : "PASSED ") << fails << "\n";
    return fails ? 1 : 0;
}
