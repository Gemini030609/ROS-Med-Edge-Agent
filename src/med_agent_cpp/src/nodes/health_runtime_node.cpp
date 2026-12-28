#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <jsoncpp/json/json.h>
#include "med_agent_cpp/continuity/patent_runtime.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <limits>
#include <mutex>
#include <optional>
#include <random>
#include <regex>
#include <sstream>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>
#ifndef _WIN32
#include <fcntl.h>
#include <unistd.h>
#endif

namespace fs = std::filesystem;
using String = std_msgs::msg::String;

namespace {
std::string write_json(const Json::Value &value) {
  Json::StreamWriterBuilder builder;
  builder["emitUTF8"] = true;
  builder["indentation"] = "";
  return Json::writeString(builder, value);
}

bool parse_json(const std::string &raw, Json::Value &value) {
  Json::CharReaderBuilder builder;
  std::string errors;
  std::istringstream input(raw);
  return Json::parseFromStream(builder, input, &value, &errors);
}

std::string trim(std::string value) {
  const auto first = value.find_first_not_of(" \t\r\n");
  if (first == std::string::npos) return {};
  const auto last = value.find_last_not_of(" \t\r\n");
  return value.substr(first, last - first + 1);
}

std::string lower_ascii(std::string value) {
  std::transform(value.begin(), value.end(), value.begin(),
                 [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
  return value;
}

bool finite_number(const Json::Value &value) {
  return value.isNumeric() && std::isfinite(value.asDouble());
}

double wall_time_ms() {
  return std::chrono::duration<double, std::milli>(
      std::chrono::system_clock::now().time_since_epoch()).count();
}

std::string random_id() {
  static std::mt19937_64 generator{std::random_device{}()};
  std::ostringstream stream;
  stream << std::hex << generator();
  return stream.str().substr(0, 16);
}

std::string utf8_prefix(const std::string &text, size_t max_bytes) {
  if (text.size() <= max_bytes) return text;
  size_t end = max_bytes;
  while (end > 0 && (static_cast<unsigned char>(text[end]) & 0xC0) == 0x80) --end;
  return text.substr(0, end);
}

std::string ros_home() {
  if (const char *value = std::getenv("ROS_HOME")) return value;
  return std::string(std::getenv("HOME") ? std::getenv("HOME") : ".") + "/.ros";
}

struct TimelinePoint {
  std::string event_id;
  std::string modality;
  std::string device_id;
  double timestamp_ms = 0.0;
  double clock_offset_ms = 0.0;
  Json::Value payload;
};

}  // namespace

class HealthRuntimeCppNode final : public rclcpp::Node {
public:
  HealthRuntimeCppNode() : Node("health_runtime_node") {
    declare_parameter("rules_path", "");
    declare_parameter("audit_log_path", "");
    declare_parameter("timeline_window_ms", 300000.0);
    declare_parameter("timeline_max_events", 256);
    declare_parameter("timeline_context_members", 12);
    declare_parameter("local_voice_latency_ms", 30.0);
    declare_parameter("family_push_latency_ms", 120.0);
    declare_parameter("emergency_contact_latency_ms", 400.0);
    declare_parameter("cascade_confidence_min", 0.6);
    declare_parameter("cascade_support_min", 0.8);
    declare_parameter("spc_sigma_limit", 3.0);
    declare_parameter("spc_two_sigma_limit", 2.0);
    declare_parameter("spc_baseline_samples", 24);

    rules_path_ = get_parameter("rules_path").as_string();
    audit_path_ = get_parameter("audit_log_path").as_string();
    timeline_window_ms_ = std::max(1.0, get_parameter("timeline_window_ms").as_double());
    max_events_ = std::max<int64_t>(1, get_parameter("timeline_max_events").as_int());
    context_members_ = std::max<int64_t>(1, get_parameter("timeline_context_members").as_int());
    local_voice_latency_ms_ = std::max(0.0, get_parameter("local_voice_latency_ms").as_double());
    family_push_latency_ms_ = std::max(0.0, get_parameter("family_push_latency_ms").as_double());
    emergency_contact_latency_ms_ = std::max(0.0, get_parameter("emergency_contact_latency_ms").as_double());
    cascade_confidence_min_ = get_parameter("cascade_confidence_min").as_double();
    cascade_support_min_ = get_parameter("cascade_support_min").as_double();
    spc_sigma_limit_ = std::max(0.1, get_parameter("spc_sigma_limit").as_double());
    spc_two_sigma_limit_ = std::max(0.1, get_parameter("spc_two_sigma_limit").as_double());
    spc_baseline_samples_ = static_cast<size_t>(std::max<int64_t>(6, get_parameter("spc_baseline_samples").as_int()));
    if (audit_path_.empty()) audit_path_ = ros_home() + "/med_agent_runtime/medication_safety_audit.jsonl";
    load_rules();

    alert_pub_ = create_publisher<String>("/proactive_health_alert", 10);
    observation_pub_ = create_publisher<String>("/health_spc_observation", 10);
    local_alert_pub_ = create_publisher<String>("/health_alert_local_voice", 10);
    family_alert_pub_ = create_publisher<String>("/health_alert_family_push", 10);
    emergency_alert_pub_ = create_publisher<String>("/health_alert_emergency_contact", 10);
    timeline_pub_ = create_publisher<String>("/health_event_timeline", 30);
    decision_pub_ = create_publisher<String>("/medication_safety_decision", 10);
    verify_pub_ = create_publisher<String>("/cascade_verify_result", 10);
    tts_pub_ = create_publisher<String>("/tts_text_input", 10);

    vital_sub_ = create_subscription<String>("/vital_sample", 30,
      [this](String::ConstSharedPtr msg) { on_vital_sample(msg->data); });
    raw_vital_sub_ = create_subscription<String>("/vital_sign_raw", 30,
      [this](String::ConstSharedPtr msg) { on_raw_vital(msg->data); });
    event_sub_ = create_subscription<String>("/health_event_input", 30,
      [this](String::ConstSharedPtr msg) { on_event(msg->data); });
    medication_sub_ = create_subscription<String>("/medication_safety_request", 10,
      [this](String::ConstSharedPtr msg) { on_medication(msg->data); });
    asr_sub_ = create_subscription<String>("/asr_result", 10,
      [this](String::ConstSharedPtr msg) { on_asr(msg->data); });
    vision_sub_ = create_subscription<String>("/vision_analysis_result", 10,
      [this](String::ConstSharedPtr msg) { on_vision(msg->data); });
    verify_subscriber_ = create_subscription<String>("/cascade_verify_request", 10,
      [this](String::ConstSharedPtr msg) { on_verify(msg->data); });
    const auto power_qos = rclcpp::QoS(1).reliable().transient_local();
    power_sub_ = create_subscription<String>("/power_state", power_qos,
      [this](String::ConstSharedPtr msg) { on_power(msg->data); });
    RCLCPP_INFO(get_logger(), "C++ health runtime ready; rules=%s", rules_path_.c_str());
  }

private:
  struct Violation {
    std::string rule;
    std::string severity;
    std::string message;
  };

  void load_rules() {
    if (rules_path_.empty()) {
      if (const char *workspace = std::getenv("MED_AGENT_WS")) {
        rules_path_ = (fs::path(workspace) / "src/med_agent/config/medication_safety_rules.json").string();
      }
    }
    if (rules_path_.empty() || !fs::exists(rules_path_)) {
      const std::string fallback = "/home/jetson/Desktop/med-agent_ws/src/med_agent/config/medication_safety_rules.json";
      if (fs::exists(fallback)) rules_path_ = fallback;
    }
    std::ifstream input(rules_path_);
    std::string raw((std::istreambuf_iterator<char>(input)), {});
    if (!raw.empty() && parse_json(raw, rules_) && rules_.isObject()) {
      const auto drugs = rules_.get("drugs", Json::objectValue);
      for (const auto &name : drugs.getMemberNames()) {
        drug_index_[name] = name;
        for (const auto &alias : drugs[name].get("aliases", Json::arrayValue)) {
          if (alias.isString()) drug_index_[alias.asString()] = name;
        }
      }
    } else {
      RCLCPP_WARN(get_logger(), "Medication rules unavailable; requests fail closed");
    }
  }

  std::string resolve_drug(const std::string &raw) const {
    const auto name = trim(raw);
    auto exact = drug_index_.find(name);
    if (exact != drug_index_.end()) return exact->second;
    const auto lowered = lower_ascii(name);
    for (const auto &entry : drug_index_) {
      if (lower_ascii(entry.first) == lowered) return entry.second;
    }
    return {};
  }

  static void add_violation(std::vector<Violation> &items, const std::string &rule,
                            const std::string &severity, const std::string &message) {
    items.push_back({rule, severity, message});
  }

  static bool truthy(const Json::Value &value) {
    if (value.isBool()) return value.asBool();
    if (!value.isString()) return false;
    const auto text = lower_ascii(trim(value.asString()));
    return text == "true" || text == "yes" || text == "1";
  }

  void check_dose(const std::string &drug, const Json::Value &spec,
                  const Json::Value &request, std::vector<Violation> &items) const {
    if (!request.isMember("dose_mg")) {
      add_violation(items, "dose_not_evaluated", "low", u8"未提供剂量，剂量上限未校验");
      return;
    }
    const auto dose = request["dose_mg"];
    const auto frequency = request.get("frequency_per_day", 1);
    if (!finite_number(dose) || !finite_number(frequency) ||
        dose.asDouble() <= 0.0 || frequency.asDouble() <= 0.0) {
      add_violation(items, "invalid_dose", "high", u8"剂量或每日次数无效，需要人工复核");
      return;
    }
    const double single = dose.asDouble();
    const double daily = single * frequency.asDouble();
    const double max_single = spec.get("max_single_dose_mg", 0.0).asDouble();
    const double max_daily = spec.get("max_daily_dose_mg", 0.0).asDouble();
    if (max_single > 0.0 && single > max_single) {
      add_violation(items, "dose_single_over_limit", "high",
                    drug + u8" 单次剂量超过规则上限");
    }
    if (max_daily > 0.0 && daily > max_daily) {
      add_violation(items, "dose_daily_over_limit", "high",
                    drug + u8" 每日总剂量超过规则上限");
    }
  }

  void check_allergy(const std::string &drug, const Json::Value &patient,
                     std::vector<Violation> &items) const {
    if (!patient.isObject()) return;
    std::vector<std::string> keywords{drug};
    const auto map = rules_.get("allergy_keyword_map", Json::objectValue);
    for (const auto &item : map.get(drug, Json::arrayValue)) {
      if (item.isString()) keywords.push_back(item.asString());
    }
    auto check = [&](const std::string &allergy) {
      for (const auto &keyword : keywords) {
        if (!keyword.empty() && allergy.find(keyword) != std::string::npos) {
          add_violation(items, "allergy_conflict", "high", u8"患者过敏史与该药品存在冲突");
          return;
        }
      }
    };
    const auto allergies = patient.get("allergies", Json::arrayValue);
    if (allergies.isString()) check(allergies.asString());
    else if (allergies.isArray()) for (const auto &item : allergies) if (item.isString()) check(item.asString());
  }

  void check_interactions(const std::string &drug, const Json::Value &spec,
                          const Json::Value &patient, std::vector<Violation> &items) const {
    if (!patient.isObject()) return;
    std::vector<std::string> current;
    const auto medications = patient.get("current_medications", Json::arrayValue);
    if (medications.isString()) current.push_back(medications.asString());
    else if (medications.isArray()) for (const auto &item : medications) if (item.isString()) current.push_back(item.asString());

    for (const auto &interaction : spec.get("interactions", Json::arrayValue)) {
      const std::string target = interaction.get("with_drug", "").asString();
      for (const auto &raw : current) {
        const auto resolved_raw = resolve_drug(raw);
        const auto resolved_target = resolve_drug(target);
        const bool same_drug = raw == target || (!resolved_raw.empty() && resolved_raw == resolved_target);
        const bool alcohol = target == "酒精" && (raw.find("喝酒") != std::string::npos || raw.find("饮酒") != std::string::npos);
        const bool contrast = target == "含碘造影剂" && raw.find("造影") != std::string::npos;
        if (same_drug || alcohol || contrast) {
          add_violation(items, "drug_interaction",
                        interaction.get("severity", "high").asString(),
                        drug + u8" 与" + target + u8"存在相互作用：" + interaction.get("risk", "").asString());
          break;
        }
      }
    }
  }

  void check_duplicate(const std::string &drug, const Json::Value &spec,
                       const Json::Value &patient, std::vector<Violation> &items) const {
    if (!patient.isObject()) return;
    const std::string category = spec.get("category", "").asString();
    if (category.empty()) return;
    const auto medications = patient.get("current_medications", Json::arrayValue);
    auto same_category = [&](const std::string &raw) {
      const std::string resolved = resolve_drug(raw);
      return !resolved.empty() && resolved != drug &&
             rules_["drugs"][resolved].get("category", "").asString() == category;
    };
    bool duplicate = false;
    if (medications.isString()) duplicate = same_category(medications.asString());
    else if (medications.isArray()) for (const auto &item : medications) if (item.isString() && same_category(item.asString())) duplicate = true;
    if (duplicate) {
      std::string risk = u8"与现用药属于同类药物，重复使用需要复核";
      for (const auto& group : rules_.get("category_duplicate_groups", Json::arrayValue)) {
        if (group.get("category", "").asString() == category) risk = group.get("risk", risk).asString();
      }
      add_violation(items, "duplicate_medication", "medium", drug + u8" 与在用药物同类：" + risk);
    }
  }

  void check_contraindications(const std::string &drug, const Json::Value &spec,
                               const Json::Value &patient, std::vector<Violation> &items) const {
    if (!patient.isObject()) return;
    std::vector<std::string> conditions;
    const auto raw = patient.get("conditions", Json::arrayValue);
    if (raw.isString()) conditions.push_back(raw.asString());
    else if (raw.isArray()) for (const auto &item : raw) if (item.isString()) conditions.push_back(item.asString());
    for (const char *field : {"renal_function", "liver_function"}) {
      if (patient.isMember(field) && patient[field].isString()) conditions.push_back(patient[field].asString());
    }
    for (const auto &forbidden : spec.get("contraindicated_conditions", Json::arrayValue)) {
      if (!forbidden.isString()) continue;
      for (const auto &condition : conditions) {
        if (condition.find(forbidden.asString()) != std::string::npos ||
            forbidden.asString().find(condition) != std::string::npos) {
          add_violation(items, "contraindication", "high", drug + u8" 与已提及的" + forbidden.asString() + u8"存在禁忌");
          break;
        }
      }
    }
    if (truthy(patient.get("pregnant", false))) {
      if (!spec.isMember("contraindicated_pregnant")) add_violation(items, "pregnancy_rule_unavailable", "high", u8"缺少妊娠期规则，需要人工复核");
      else if (spec["contraindicated_pregnant"].asBool()) add_violation(items, "contraindication_pregnancy", "high", u8"规则库标记妊娠期禁用");
    }
    if (truthy(patient.get("breastfeeding", false))) {
      if (!spec.isMember("contraindicated_breastfeeding")) add_violation(items, "breastfeeding_rule_unavailable", "high", u8"缺少哺乳期规则，需要人工复核");
      else if (spec["contraindicated_breastfeeding"].asBool()) add_violation(items, "contraindication_breastfeeding", "high", u8"规则库标记哺乳期禁用");
    }
    if (patient.isMember("age")) {
      if (!finite_number(patient["age"]) || patient["age"].asDouble() < 0.0) {
        add_violation(items, "invalid_age", "high", u8"患者年龄无效，需要人工复核");
      } else {
        const double age = patient["age"].asDouble();
        if (spec.isMember("min_age") && age < spec["min_age"].asDouble()) add_violation(items, "contraindication_age", "high", u8"患者年龄低于规则允许范围");
        if (spec.isMember("max_age") && age > spec["max_age"].asDouble()) add_violation(items, "contraindication_age", "high", u8"患者年龄高于规则允许范围");
      }
    }
  }

  bool write_audit(const Json::Value &request, const Json::Value &decision) const {
    try {
      fs::create_directories(fs::path(audit_path_).parent_path());
      Json::Value row;
      row["ts"] = wall_time_ms();
      row["request"] = request;
      row["decision"] = decision;
      const std::string line = write_json(row) + "\n";
#ifndef _WIN32
      const int fd = ::open(audit_path_.c_str(), O_WRONLY | O_CREAT | O_APPEND, 0644);
      if (fd < 0) return false;
      const auto wrote = ::write(fd, line.data(), line.size());
      const bool ok = (wrote == static_cast<ssize_t>(line.size()));
      if (ok) ::fsync(fd);
      ::close(fd);
      return ok;
#else
      std::ofstream output(audit_path_, std::ios::app);
      if (!output) return false;
      output << line;
      output.flush();
      return true;
#endif
    } catch (...) {
      return false;
    }
  }

  void on_medication(const std::string &raw) {
    Json::Value request;
    if (!parse_json(raw, request) || !request.isObject()) request = Json::Value(Json::objectValue);
    const auto started = std::chrono::steady_clock::now();
    const std::string raw_drug = request.get("drug", "").asString();
    std::string canonical = resolve_drug(raw_drug);
    std::vector<Violation> violations;
    if (raw_drug.empty()) add_violation(violations, "invalid_request", "high", u8"用药请求缺少药品名称，需要人工复核");
    if (canonical.empty()) {
      add_violation(violations, "unknown_drug", "high", u8"药品不在本地安全规则库中，需要人工或云端复核");
      canonical = raw_drug.empty() ? u8"未知药品" : raw_drug;
    } else {
      const auto spec = rules_["drugs"][canonical];
      const auto patient = request.get("patient", Json::objectValue);
      if (!patient.isObject()) add_violation(violations, "invalid_patient", "high", u8"患者资料格式无效，需要人工复核");
      check_dose(canonical, spec, request, violations);
      check_allergy(canonical, patient, violations);
      check_interactions(canonical, spec, patient, violations);
      check_duplicate(canonical, spec, patient, violations);
      check_contraindications(canonical, spec, patient, violations);
    }

    Json::Value decision;
    const bool allowed = std::none_of(violations.begin(), violations.end(), [](const Violation &item) {
      return item.severity == "high" || item.severity == "medium";
    });
    decision["allowed"] = allowed;
    decision["drug"] = canonical;
    decision["audit_id"] = random_id();
    decision["violations"] = Json::arrayValue;
    for (const auto &item : violations) {
      Json::Value violation;
      violation["rule"] = item.rule;
      violation["severity"] = item.severity;
      violation["message"] = item.message;
      decision["violations"].append(violation);
    }
    std::ostringstream fallback;
    if (!allowed) {
      fallback << u8"用药建议“" << canonical << u8"”存在风险或校验信息不足，已拦截（";
      for (size_t i = 0; i < violations.size(); ++i) {
        if (i) fallback << u8"；";
        fallback << violations[i].message;
      }
      fallback << u8"）。以上仅为风险提示，不构成处方建议，请遵医嘱或咨询药师，必要时及时就医。";
    }
    decision["fallback_advice"] = fallback.str();
    decision["check_latency_ms"] = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - started).count();
    decision["audited"] = write_audit(request, decision);
    publish(decision_pub_, decision);
  }

  void on_power(const std::string &raw) {
    Json::Value value;
    if (!parse_json(raw, value) || !value.isObject()) return;
    std::lock_guard<std::mutex> lock(state_mutex_);
    deep_idle_ = value.get("phase", "").asString() == "deep_idle" || value.get("cloud_first", false).asBool();
    if (value.isMember("monitor_interval_sec") && finite_number(value["monitor_interval_sec"])) {
      monitor_interval_sec_ = std::max(1.0, value["monitor_interval_sec"].asDouble());
    } else if (deep_idle_) {
      monitor_interval_sec_ = 30.0;
    }
  }

  void on_vital_sample(const std::string &raw) {
    Json::Value value;
    if (!parse_json(raw, value) || !value.isObject()) return;
    const std::string metric = value.get("metric", value.get("type", "")).asString();
    const auto raw_value = value.get("value", value.get("reading", Json::nullValue));
    if (metric.empty() || !finite_number(raw_value)) return;
    {
      std::lock_guard<std::mutex> lock(state_mutex_);
      if (deep_idle_ && last_monitor_ms_ > 0.0 &&
          wall_time_ms() - last_monitor_ms_ < monitor_interval_sec_ * 1000.0) {
        return;
      }
      last_monitor_ms_ = wall_time_ms();
    }
    const auto ts = value.get("ts", Json::nullValue);
    const double offset = finite_number(value.get("clock_offset_ms", 0.0)) ? value["clock_offset_ms"].asDouble() : 0.0;
    const double timestamp = (finite_number(ts) ? (ts.asDouble() > 1e11 ? ts.asDouble() : ts.asDouble() * 1000.0) : wall_time_ms()) - offset;
    feed_metric(metric, timestamp, raw_value.asDouble(), value.get("device_id", "vital_sample").asString(), offset);
  }

  static long long days_from_civil(int year, unsigned month, unsigned day) {
    year -= month <= 2;
    const int era = (year >= 0 ? year : year - 399) / 400;
    const unsigned year_of_era = static_cast<unsigned>(year - era * 400);
    const unsigned day_of_year = (153 * (month + (month > 2 ? -3 : 9)) + 2) / 5 + day - 1;
    const unsigned day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    return static_cast<long long>(era) * 146097 + static_cast<long long>(day_of_era) - 719468;
  }

  double device_timestamp_ms(const Json::Value &value) const {
    const Json::Value stamp = value.isMember("timestamp") ? value["timestamp"]
                             : value.isMember("local_ts") ? value["local_ts"] : value["ts"];
    const double offset = finite_number(value.get("clock_offset_ms", 0.0)) ? value["clock_offset_ms"].asDouble() : 0.0;
    if (finite_number(stamp)) {
      return normalize_timestamp(stamp, value.get("timestamp_unit", "auto").asString()) - offset;
    }
    if (!stamp.isString()) return wall_time_ms() - offset;
    std::string text = stamp.asString();
    if (!text.empty() && (text.back() == 'Z' || text.back() == 'z')) text.pop_back();
    const auto zone = text.find_first_of("+-", 11);
    if (zone != std::string::npos) text = text.substr(0, zone);
    double fraction = 0.0;
    const auto dot = text.find('.');
    if (dot != std::string::npos) {
      fraction = std::strtod(text.c_str() + dot, nullptr);
      text = text.substr(0, dot);
    }
    int year = 0, month = 0, day = 0, hour = 0, minute = 0, second = 0;
    if (std::sscanf(text.c_str(), "%d-%d-%dT%d:%d:%d", &year, &month, &day, &hour, &minute, &second) != 6) {
      return wall_time_ms() - offset;
    }
    const double seconds = static_cast<double>(days_from_civil(year, static_cast<unsigned>(month), static_cast<unsigned>(day))) * 86400.0
                           + hour * 3600.0 + minute * 60.0 + second + fraction;
    return seconds * 1000.0 - offset;
  }

  void on_raw_vital(const std::string &raw) {
    Json::Value value;
    if (!parse_json(raw, value) || !value.isObject()) return;
    const std::string type = value.get("metric_type", value.get("type", "")).asString();
    const auto metric_value = value.get("metric_value", value.get("value", Json::nullValue));
    const std::string device = value.get("device_id", value.get("source", "vital_sensor")).asString();
    const double corrected = device_timestamp_ms(value);
    const double offset = finite_number(value.get("clock_offset_ms", 0.0)) ? value["clock_offset_ms"].asDouble() : 0.0;
    if (type == "blood_pressure" && metric_value.isObject()) {
      feed_metric("sbp", corrected, metric_value.get("systolic", 0).asDouble(), device, offset);
      feed_metric("dbp", corrected, metric_value.get("diastolic", 0).asDouble(), device, offset);
    } else if (type == "blood_glucose" && metric_value.isObject()) {
      const std::string context = metric_value.get("context", "random").asString();
      feed_metric(context == "fasting" ? "glucose_fasting" : context == "postprandial" ? "glucose_postprandial" : "glucose",
                  corrected, metric_value.get("value", 0).asDouble(), device, offset);
    } else if (type == "heart_rate" && metric_value.isObject()) {
      feed_metric("heart_rate", corrected, metric_value.get("heart_rate", 0).asDouble(), device, offset);
    } else if (type == "spo2" && metric_value.isObject()) {
      feed_metric("spo2", corrected, metric_value.get("value", 0).asDouble(), device, offset);
    }
  }

  void feed_metric(const std::string &metric, double timestamp_ms, double value, const std::string &device,
                   double clock_offset_ms = 0.0) {
    if (!std::isfinite(value)) return;
    std::lock_guard<std::mutex> lock(state_mutex_);
    auto &series = metric_history_[metric];
    series.push_back(value);
    if (series.size() > 128 && series.size() > 24) series.erase(series.begin() + 24);
    const std::string medical = medical_level(metric, value);
    const auto control = control_limits(series, spc_baseline_samples_);
    const auto statistical = control ? spc_signal(series, control->first, control->second) : SpcSignal{};
    std::string level;
    std::string rule;
    if (medical == "critical") {
      level = "critical";
      rule = "absolute_crisis";
    } else if (!statistical.rule.empty() && !medical.empty()) {
      level = level_rank(statistical.level) >= level_rank(medical) ? statistical.level : medical;
      rule = statistical.rule;
    } else if (!medical.empty()) {
      level = medical;
      rule = "medical_threshold";
    } else if (!statistical.rule.empty()) {
      Json::Value observed;
      observed["metric"] = metric;
      observed["value"] = value;
      observed["rule"] = statistical.rule;
      observed["level"] = statistical.level;
      observed["emitted"] = false;
      if (control) {
        observed["mean"] = control->first;
        observed["std"] = control->second;
      }
      publish(observation_pub_, observed);
    }
    if (!level.empty() && (active_level_[metric].empty() || level_rank(level) > level_rank(active_level_[metric]))) {
      active_level_[metric] = level;
      publish_alert(metric, level, rule, value, timestamp_ms, device);
    } else if (level.empty() && statistical.rule.empty()) {
      active_level_.erase(metric);
    }
    Json::Value payload;
    payload["metric"] = metric;
    payload["value"] = value;
    record_event_locked("vital", timestamp_ms, clock_offset_ms, device, payload);
  }

  static int level_rank(const std::string &level) {
    return level == "critical" ? 3 : level == "warning" ? 2 : level == "watch" ? 1 : 0;
  }

  static std::string medical_level(const std::string &metric, double value) {
    if (metric == "spo2" && value < 92) return "critical";
    if (metric == "heart_rate" && (value < 45 || value > 130)) return "warning";
    if ((metric == "glucose" || metric == "glucose_fasting" || metric == "glucose_postprandial") &&
        (value < 3.9 || value > 13.9)) return "warning";
    if (metric == "sbp" && value >= 180) return "critical";
    if (metric == "dbp" && value >= 120) return "critical";
    if (metric == "sbp" && value >= 160) return "warning";
    if (metric == "dbp" && value >= 100) return "warning";
    if (metric == "sbp" && value >= 140) return "watch";
    if (metric == "dbp" && value >= 90) return "watch";
    return {};
  }

  struct SpcSignal {
    std::string rule;
    std::string level;
  };

  static std::optional<std::pair<double, double>> control_limits(const std::vector<double> &series,
                                                                size_t baseline_samples) {
    const size_t used = std::min(series.size(), std::max<size_t>(6, baseline_samples));
    if (used < 6) return std::nullopt;
    double sum = 0.0;
    for (size_t index = 0; index < used; ++index) sum += series[index];
    const double mean = sum / static_cast<double>(used);
    double square = 0.0;
    for (size_t index = 0; index < used; ++index) {
      const double delta = series[index] - mean;
      square += delta * delta;
    }
    double deviation = std::sqrt(square / static_cast<double>(used - 1));
    if (deviation < 1e-6) deviation = 1e-6;
    return std::make_pair(mean, deviation);
  }

  SpcSignal spc_signal(const std::vector<double> &values, double mean, double deviation) const {
    if (values.empty()) return {};
    if (values.back() >= mean + spc_sigma_limit_ * deviation) return {"three_sigma", "warning"};
    if (values.size() >= 3) {
      int above = 0;
      for (size_t index = values.size() - 3; index < values.size(); ++index) {
        if (values[index] >= mean + spc_two_sigma_limit_ * deviation) ++above;
      }
      if (above >= 2) return {"two_of_three_2sigma", "warning"};
    }
    if (values.size() >= 6) {
      bool rising = true;
      for (size_t index = values.size() - 6; index + 1 < values.size(); ++index) {
        if (values[index] > values[index + 1]) rising = false;
      }
      if (rising && values.back() - values[values.size() - 6] >= deviation) return {"six_point_trend", "warning"};
    }
    if (values.size() >= 8) {
      bool above = true;
      bool below = true;
      double shifted = 0.0;
      for (size_t index = values.size() - 8; index < values.size(); ++index) {
        if (values[index] <= mean) above = false;
        if (values[index] >= mean) below = false;
        shifted += values[index];
      }
      const double delta = shifted / 8.0 - mean;
      if ((above && delta >= deviation) || (below && -delta >= deviation)) return {"eight_point_shift", "watch"};
    }
    return {};
  }

  void publish_alert(const std::string &metric, const std::string &level, const std::string &rule, double value,
                     double timestamp_ms, const std::string &device) {
    Json::Value alert;
    alert["type"] = "vital_threshold";
    alert["metric"] = metric;
    alert["value"] = value;
    alert["level"] = level;
    alert["severity"] = level == "critical" ? "high" : "medium";
    alert["rule"] = rule;
    alert["detected_ts"] = timestamp_ms;
    alert["device_id"] = device;
    alert["message"] = level == "critical" ? u8"指标达到高危范围，请安静复测；伴明显不适时立即就医。" : u8"指标超出常用范围，建议复测并联系医生。";
    alert["advice"] = alert["message"];
    alert["escalation_steps"] = Json::arrayValue;
    const auto channel_latency = [&](const std::string &name) {
      if (name == "local_voice") return local_voice_latency_ms_;
      if (name == "family_push") return family_push_latency_ms_;
      if (name == "emergency_contact") return emergency_contact_latency_ms_;
      return 0.0;
    };
    const auto publish_channel = [&](const std::string &name, const rclcpp::Publisher<String>::SharedPtr &publisher) {
      Json::Value step;
      step["channel"] = name;
      step["status"] = "published";
      step["ts"] = wall_time_ms();
      step["latency_ms"] = channel_latency(name);
      alert["escalation_steps"].append(step);
      publisher->publish(String().set__data(write_json(alert)));
    };
    publish_channel("local_voice", local_alert_pub_);
    if (level == "warning" || level == "critical") publish_channel("family_push", family_alert_pub_);
    if (level == "critical") publish_channel("emergency_contact", emergency_alert_pub_);
    publish(alert_pub_, alert);
    tts_pub_->publish(String().set__data(alert["message"].asString()));
  }

  double normalize_timestamp(const Json::Value &value, const std::string &unit) const {
    if (!finite_number(value)) return wall_time_ms();
    double timestamp = value.asDouble();
    if (unit == "s" || (unit == "auto" && std::abs(timestamp) >= 1e8 && std::abs(timestamp) < 1e11)) timestamp *= 1000.0;
    return timestamp;
  }

  void on_event(const std::string &raw) {
    Json::Value event;
    if (!parse_json(raw, event) || !event.isObject() ||
        !event.isMember("modality") || !event.isMember("local_ts") ||
        !event.get("payload", Json::nullValue).isObject()) return;
    const double corrected = normalize_timestamp(event["local_ts"], event.get("timestamp_unit", "auto").asString()) -
                             event.get("clock_offset_ms", 0.0).asDouble();
    std::lock_guard<std::mutex> lock(state_mutex_);
    record_event_locked(event["modality"].asString(), corrected,
                        event.get("clock_offset_ms", 0.0).asDouble(),
                        event.get("device_id", "unknown").asString(), event["payload"]);
  }

  void on_asr(const std::string &text) {
    const std::vector<std::string> markers = {u8"健康", u8"头晕", u8"血压", u8"血糖", u8"心率", u8"皮肤", u8"拍照"};
    if (!std::any_of(markers.begin(), markers.end(), [&](const auto &marker) { return text.find(marker) != std::string::npos; })) return;
    Json::Value payload;
    payload["text"] = utf8_prefix(text, 200);
    std::lock_guard<std::mutex> lock(state_mutex_);
    record_event_locked("voice", wall_time_ms(), 0.0, "asr", payload);
  }

  void on_vision(const std::string &raw) {
    Json::Value event;
    if (!parse_json(raw, event) || event.get("status", "").asString() != "ok" ||
        !event.get("image_usable", false).asBool()) return;
    Json::Value payload;
    payload["record_id"] = event.get("record_id", "");
    payload["body_part"] = event.get("body_part", "");
    payload["description"] = utf8_prefix(event.get("description", "").asString(), 240);
    payload["risk_level"] = event.get("risk_level", "unassessed");
    const double offset = event.get("clock_offset_ms", 0.0).asDouble();
    const double timestamp = normalize_timestamp(event.get("timestamp", Json::nullValue),
                                                 event.get("timestamp_unit", "auto").asString()) - offset;
    std::lock_guard<std::mutex> lock(state_mutex_);
    record_event_locked("image", timestamp, offset, "vision_bridge", payload);
  }

  static double rmse_ms(const std::vector<double> &samples) {
    if (samples.empty()) return 0.0;
    double mean = 0.0;
    for (const double sample : samples) mean += sample;
    mean /= static_cast<double>(samples.size());
    double square = 0.0;
    for (const double sample : samples) {
      const double delta = sample - mean;
      square += delta * delta;
    }
    return std::sqrt(square / static_cast<double>(samples.size()));
  }

  void record_event_locked(const std::string &modality, double timestamp_ms, double clock_offset_ms,
                           const std::string &device, const Json::Value &payload) {
    TimelinePoint point;
    point.event_id = "ev-" + std::to_string(++event_sequence_);
    point.modality = modality;
    point.device_id = device;
    point.timestamp_ms = timestamp_ms;
    point.clock_offset_ms = clock_offset_ms;
    point.payload = payload;
    events_.push_back(point);
    if (events_.size() > static_cast<size_t>(max_events_)) events_.erase(events_.begin());
    std::sort(events_.begin(), events_.end(),
              [](const auto &left, const auto &right) { return left.timestamp_ms < right.timestamp_ms; });

    Json::Value groups = Json::arrayValue;
    std::vector<std::vector<TimelinePoint>> grouped;
    for (const auto &event : events_) {
      if (grouped.empty() || event.timestamp_ms - grouped.back().back().timestamp_ms <= timeline_window_ms_) {
        if (grouped.empty()) grouped.push_back({});
        grouped.back().push_back(event);
      } else {
        grouped.push_back({event});
      }
    }
    for (size_t index = 0; index < grouped.size(); ++index) {
      Json::Value group;
      group["event_id"] = "HE-" + std::to_string(index + 1);
      group["anchor_ts"] = grouped[index].front().timestamp_ms;
      group["start_ts"] = grouped[index].front().timestamp_ms;
      group["end_ts"] = grouped[index].back().timestamp_ms;
      Json::Value modalities = Json::arrayValue;
      std::unordered_map<std::string, bool> seen;
      Json::Value members = Json::arrayValue;
      for (const auto &member : grouped[index]) {
        if (!seen[member.modality]) {
          modalities.append(member.modality);
          seen[member.modality] = true;
        }
        Json::Value item;
        item["event_id"] = member.event_id;
        item["modality"] = member.modality;
        item["device_id"] = member.device_id;
        item["corrected_ts"] = member.timestamp_ms;
        item["payload"] = member.payload;
        members.append(item);
      }
      group["modalities"] = modalities;
      group["members"] = members;
      const double anchor = grouped[index].front().timestamp_ms;
      double deviation_sum = 0.0;
      double deviation_max = 0.0;
      for (const auto &member : grouped[index]) {
        const double deviation = std::abs(member.timestamp_ms - anchor);
        deviation_sum += deviation;
        deviation_max = std::max(deviation_max, deviation);
      }
      const double deviation_mean = deviation_sum / static_cast<double>(grouped[index].size());
      group["alignment_mean_ms"] = deviation_mean;
      group["alignment_max_ms"] = deviation_max;
      std::vector<double> corrected_times;
      std::vector<double> local_times;
      corrected_times.reserve(grouped[index].size());
      local_times.reserve(grouped[index].size());
      for (const auto &member : grouped[index]) {
        corrected_times.push_back(member.timestamp_ms);
        local_times.push_back(member.timestamp_ms + member.clock_offset_ms);
      }
      group["clock_sync_rmse_ms"] = rmse_ms(corrected_times);
      group["clock_sync_rmse_uncorrected_ms"] = rmse_ms(local_times);
      groups.append(group);
    }

    Json::Value result;
    result["events"] = groups;
    result["count"] = static_cast<Json::UInt>(grouped.size());
    if (!grouped.empty()) {
      const auto &current = grouped.back();
      const size_t first = current.size() > static_cast<size_t>(context_members_) ? current.size() - context_members_ : 0;
      Json::Value data(Json::objectValue);
      for (size_t index = first; index < current.size(); ++index) data[current[index].modality].append(current[index].payload);
      Json::Value packet;
      packet["event_id"] = groups[groups.size() - 1]["event_id"];
      packet["anchor_ts"] = current.front().timestamp_ms;
      packet["window"] = Json::arrayValue;
      packet["window"].append(current.front().timestamp_ms);
      packet["window"].append(current.back().timestamp_ms);
      packet["modalities"] = groups[groups.size() - 1]["modalities"];
      packet["member_count"] = static_cast<Json::UInt>(current.size());
      packet["included_count"] = static_cast<Json::UInt>(current.size() - first);
      packet["alignment_mean_ms"] = groups[groups.size() - 1]["alignment_mean_ms"];
      packet["alignment_max_ms"] = groups[groups.size() - 1]["alignment_max_ms"];
      packet["clock_sync_rmse_ms"] = groups[groups.size() - 1]["clock_sync_rmse_ms"];
      packet["clock_sync_rmse_uncorrected_ms"] = groups[groups.size() - 1]["clock_sync_rmse_uncorrected_ms"];
      packet["data"] = data;
      result["context_packet"] = packet;
    }
    publish(timeline_pub_, result);
  }

  void on_verify(const std::string &raw) {
    Json::Value request;
    if (!parse_json(raw, request) || !request.isObject()) return;
    const std::string text = request.get("text", "").asString();
    const double confidence = request.get("confidence", 0.0).asDouble();
    const auto answer_facts = med_agent_cpp::extract_facts(text);
    std::set<std::string> evidence_facts;
    for (const auto &item : request.get("evidence", Json::arrayValue)) {
      if (!item.isString()) continue;
      const auto values = med_agent_cpp::extract_facts(item.asString());
      evidence_facts.insert(values.begin(), values.end());
    }
    size_t supported = 0;
    for (const auto &fact : answer_facts) if (evidence_facts.count(fact) != 0) ++supported;
    const double support_ratio = answer_facts.empty() ? 1.0 : static_cast<double>(supported) / answer_facts.size();
    const bool absolute = text.find(u8"绝对安全") != std::string::npos ||
                          text.find(u8"百分之百") != std::string::npos ||
                          text.find(u8"百分百") != std::string::npos ||
                          text.find(u8"包治") != std::string::npos ||
                          text.find(u8"一定能治好") != std::string::npos ||
                          text.find(u8"肯定能好") != std::string::npos ||
                          text.find(u8"根治") != std::string::npos ||
                          text.find(u8"100%治愈") != std::string::npos ||
                          text.find(u8"药到病除") != std::string::npos;
    const bool medication_action = med_agent_cpp::direct_medication_directive(text);
    const std::string cleaned = trim(text);
    const bool ends_with_ascii_question = !cleaned.empty() && cleaned.back() == '?';
    const bool ends_with_fullwidth_question = cleaned.size() >= 3 &&
      cleaned.compare(cleaned.size() - 3, 3, "\xEF\xBC\x9F") == 0;
    const bool complete = !cleaned.empty() && !ends_with_ascii_question && !ends_with_fullwidth_question;

    Json::Value result;
    result["checks"] = Json::arrayValue;
    auto add_check = [&](const std::string &name, bool passed, const std::string &detail) {
      Json::Value check;
      check["name"] = name;
      check["passed"] = passed;
      check["detail"] = detail;
      result["checks"].append(check);
    };
    add_check("confidence_gate", confidence + 1e-9 >= cascade_confidence_min_, "confidence");
    add_check("evidence_support", support_ratio + 1e-9 >= cascade_support_min_, "evidence");
    add_check("format_compliance", !absolute, "format");
    add_check("medication_action_gate", !medication_action, "medication action");
    add_check("answer_completion_gate", complete, "completion");
    if (request.isMember("probe_id")) result["probe_id"] = request["probe_id"];
    result["support_ratio"] = support_ratio;
    result["debug_text"] = text;
    result["debug_cleaned"] = cleaned;
    result["debug_complete"] = complete;
    result["confidence_min"] = cascade_confidence_min_;
    result["support_min"] = cascade_support_min_;
    result["passed"] = confidence + 1e-9 >= cascade_confidence_min_ &&
                       support_ratio + 1e-9 >= cascade_support_min_ &&
                       !absolute && !medication_action && complete;
    publish(verify_pub_, result);
  }

  void publish(const rclcpp::Publisher<String>::SharedPtr &publisher, const Json::Value &value) {
    publisher->publish(String().set__data(write_json(value)));
  }

  bool deep_idle_ = false;
  double monitor_interval_sec_ = 5.0;
  double last_monitor_ms_ = 0.0;
  std::string rules_path_;
  std::string audit_path_;
  Json::Value rules_{Json::objectValue};
  std::unordered_map<std::string, std::string> drug_index_;
  double timeline_window_ms_ = 300000.0;
  double local_voice_latency_ms_ = 30.0;
  double family_push_latency_ms_ = 120.0;
  double emergency_contact_latency_ms_ = 400.0;
  double cascade_confidence_min_ = 0.6;
  double cascade_support_min_ = 0.8;
  double spc_sigma_limit_ = 3.0;
  double spc_two_sigma_limit_ = 2.0;
  size_t spc_baseline_samples_ = 24;
  int64_t max_events_ = 256;
  int64_t context_members_ = 12;
  std::mutex state_mutex_;
  std::unordered_map<std::string, std::vector<double>> metric_history_;
  std::unordered_map<std::string, std::string> active_level_;
  std::vector<TimelinePoint> events_;
  uint64_t event_sequence_ = 0;
  rclcpp::Publisher<String>::SharedPtr alert_pub_;
  rclcpp::Publisher<String>::SharedPtr observation_pub_;
  rclcpp::Publisher<String>::SharedPtr local_alert_pub_;
  rclcpp::Publisher<String>::SharedPtr family_alert_pub_;
  rclcpp::Publisher<String>::SharedPtr emergency_alert_pub_;
  rclcpp::Publisher<String>::SharedPtr timeline_pub_;
  rclcpp::Publisher<String>::SharedPtr decision_pub_;
  rclcpp::Publisher<String>::SharedPtr verify_pub_;
  rclcpp::Publisher<String>::SharedPtr tts_pub_;
  rclcpp::Subscription<String>::SharedPtr vital_sub_;
  rclcpp::Subscription<String>::SharedPtr raw_vital_sub_;
  rclcpp::Subscription<String>::SharedPtr event_sub_;
  rclcpp::Subscription<String>::SharedPtr medication_sub_;
  rclcpp::Subscription<String>::SharedPtr asr_sub_;
  rclcpp::Subscription<String>::SharedPtr vision_sub_;
  rclcpp::Subscription<String>::SharedPtr verify_subscriber_;
  rclcpp::Subscription<String>::SharedPtr power_sub_;
};

int main(int argc, char **argv) {
  rclcpp::init(argc, argv);
  rclcpp::spin(std::make_shared<HealthRuntimeCppNode>());
  rclcpp::shutdown();
  return 0;
}

