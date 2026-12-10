#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <interfaces/srv/health_parse.hpp>
#include <interfaces/srv/health_analysis_srv.hpp>
#include <interfaces/msg/health_analysis_result.hpp>
#include <jsoncpp/json/json.h>

#include <cmath>
#include <regex>
#include <sstream>
#include <string>

using String = std_msgs::msg::String;
using Parse = interfaces::srv::HealthParse;
using Analyze = interfaces::srv::HealthAnalysisSrv;
using Result = interfaces::msg::HealthAnalysisResult;

namespace {

bool number_after(const std::string &text, const std::string &pattern, double &value) {
  std::smatch match;
  if (!std::regex_search(text, match, std::regex(pattern))) return false;
  try { value = std::stod(match[1].str()); return std::isfinite(value); }
  catch (...) { return false; }
}

bool parse_json(const std::string &text, Json::Value &out) {
  Json::CharReaderBuilder builder;
  std::string errors;
  std::istringstream stream(text);
  return Json::parseFromStream(builder, stream, &out, &errors);
}

std::string json_string(const Json::Value &value) {
  Json::StreamWriterBuilder builder;
  builder["indentation"] = "";
  return Json::writeString(builder, value);
}

void clear_result(Analyze::Response &answer) {
  answer.success = false;
  answer.status = "unknown";
  answer.level = 0;
  answer.description = "无法识别或分析该健康指标";
  answer.needs_attention = false;
  answer.advice.clear();
  answer.metrics_json = "{}";
  answer.followup_task_title.clear();
  answer.followup_task_category.clear();
  answer.followup_task_due_date.clear();
  answer.message.clear();
}

void parse_text_impl(const std::string &text, Parse::Response &answer) {
  answer.success = false;
  answer.parsed_type.clear();
  answer.parsed_data_json = "{}";
  answer.message = "未识别健康数据";

  std::smatch match;
  if (std::regex_search(text, match,
      std::regex("(?:血压\\s*)?([0-9]{2,3})\\s*(?:/|\\s比\\s*)([0-9]{2,3})"))) {
    const int systolic = std::stoi(match[1].str());
    const int diastolic = std::stoi(match[2].str());
    if (systolic >= 60 && systolic <= 250 && diastolic >= 40 && diastolic <= 150) {
      Json::Value data;
      data["systolic"] = systolic;
      data["diastolic"] = diastolic;
      answer.success = true;
      answer.parsed_type = "blood_pressure";
      answer.parsed_data_json = json_string(data);
      answer.message = "OK";
      return;
    }
  }

  double value = 0.0;
  if (number_after(text, "(?:空腹血糖|餐后血糖|血糖值|血糖)\\s*([0-9]{1,2}(?:\\.[0-9]+)?)", value)
      && value >= 1.0 && value <= 35.0) {
    Json::Value data;
    data["value"] = value;
    data["context"] = text.find("空腹") != std::string::npos ? "fasting" :
                       (text.find("餐后") != std::string::npos || text.find("饭后") != std::string::npos ?
                        "postprandial" : "random");
    answer.success = true;
    answer.parsed_type = "blood_glucose";
    answer.parsed_data_json = json_string(data);
    answer.message = "OK";
    return;
  }

  if (number_after(text, "(?:心率|心跳|脉搏)\\s*([0-9]{2,3})", value)
      && value >= 30.0 && value <= 200.0) {
    Json::Value data;
    data["heart_rate"] = value;
    answer.success = true;
    answer.parsed_type = "heart_rate";
    answer.parsed_data_json = json_string(data);
    answer.message = "OK";
    return;
  }

  if (number_after(text, "(?:血氧|血氧饱和度|SpO2|spo2)\\s*([0-9]{2,3}(?:\\.[0-9]+)?)", value)
      && value >= 40.0 && value <= 100.0) {
    Json::Value data;
    data["value"] = value;
    answer.success = true;
    answer.parsed_type = "spo2";
    answer.parsed_data_json = json_string(data);
    answer.message = "OK";
    return;
  }

  if (number_after(text, "([0-9]+(?:\\.[0-9]+)?)\\s*(?:小时|h|个?小时)", value)
      && value > 0.0 && value <= 24.0) {
    Json::Value data;
    data["hours"] = value;
    data["quality"] = (text.find("失眠") != std::string::npos || text.find("睡不着") != std::string::npos ||
                        text.find("睡眠差") != std::string::npos || text.find("没睡好") != std::string::npos) ?
                       "poor" : "unknown";
    answer.success = true;
    answer.parsed_type = "sleep";
    answer.parsed_data_json = json_string(data);
    answer.message = "OK";
    return;
  }

  if (number_after(text, "(?:体重|体重是|我的体重|体重现在)\\s*([0-9]{2,3}(?:\\.[0-9]+)?)", value)
      && value >= 20.0 && value <= 300.0) {
    Json::Value data;
    data["weight_kg"] = value;
    answer.success = true;
    answer.parsed_type = "weight";
    answer.parsed_data_json = json_string(data);
    answer.message = "OK";
    return;
  }

  if (number_after(text, "(?:运动|走了|跑步|散步|慢走|步行).*?([0-9]{1,3})\\s*(?:分钟|min|分)", value)
      && value >= 0.0 && value <= 600.0) {
    Json::Value data;
    data["duration_minutes"] = value;
    data["intensity"] = text.find("剧烈") != std::string::npos || text.find("高强度") != std::string::npos ?
                         "high" : (text.find("散步") != std::string::npos || text.find("慢走") != std::string::npos ? "low" : "moderate");
    answer.success = true;
    answer.parsed_type = "exercise";
    answer.parsed_data_json = json_string(data);
    answer.message = "OK";
    return;
  }
}

void analyze_impl(const std::string &type, const std::string &value_json,
                  const std::string &context_json, Analyze::Response &answer) {
  clear_result(answer);
  Json::Value data;
  if (!parse_json(value_json, data) || !data.isObject()) {
    answer.message = "指标数据不是有效 JSON";
    return;
  }
  Json::Value context;
  if (!context_json.empty()) parse_json(context_json, context);
  answer.success = true;
  answer.metrics_json = json_string(data);
  answer.message = "OK";

  const auto set_normal = [&](const std::string &description, const std::string &advice) {
    answer.status = "normal"; answer.level = 1; answer.description = description;
    answer.needs_attention = false; if (!advice.empty()) answer.advice.push_back(advice);
  };
  if (type == "blood_pressure") {
    const double systolic = data.get("systolic", 0).asDouble();
    const double diastolic = data.get("diastolic", 0).asDouble();
    if (systolic >= 180.0 || diastolic >= 120.0) {
      answer.status = "critical"; answer.level = 5; answer.description = "血压达到危象范围";
      answer.needs_attention = true; answer.advice = {"请立即就医；如伴胸痛、呼吸困难或神经症状请拨打120"};
    } else if (systolic >= 140.0 || diastolic >= 90.0) {
      answer.status = (systolic >= 160.0 || diastolic >= 100.0) ? "high_stage2" : "high_stage1";
      answer.level = answer.status == "high_stage2" ? 3 : 2;
      answer.description = answer.status == "high_stage2" ? "血压达到高血压2级范围" : "血压偏高";
      answer.needs_attention = answer.status == "high_stage2";
      answer.advice = {"安静休息后复测，连续异常请联系医生"};
    } else if (systolic >= 120.0 || diastolic >= 80.0) {
      answer.status = "elevated"; answer.level = 2; answer.description = "血压正常高值";
      answer.advice = {"注意低盐饮食并规律监测"};
    } else if (systolic < 90.0 || diastolic < 60.0) {
      answer.status = "low"; answer.level = 2; answer.description = "血压偏低";
      answer.advice = {"如伴头晕、乏力或晕厥请及时就医"};
    } else set_normal("血压在常用参考范围内", "继续保持良好的生活习惯");
    return;
  }
  if (type == "blood_glucose") {
    const double value = data.get("value", 0).asDouble();
    const std::string mode = context.get("context", data.get("context", "fasting")).asString();
    const bool post = mode == "postprandial";
    if (value < 3.0) { answer.status = "critical"; answer.level = 5; answer.description = "血糖过低"; answer.needs_attention = true; answer.advice = {"立即补充快速碳水并尽快就医"}; }
    else if ((!post && value >= 7.0) || (post && value >= 11.1)) { answer.status = "high"; answer.level = 3; answer.description = post ? "餐后血糖达到糖尿病范围" : "空腹血糖达到糖尿病范围"; answer.needs_attention = true; answer.advice = {"请联系医生评估，不要自行调整药物"}; }
    else if ((!post && value >= 6.1) || (post && value >= 7.8)) { answer.status = "elevated"; answer.level = 2; answer.description = "血糖偏高"; answer.needs_attention = true; answer.advice = {"调整饮食并复测，必要时就医"}; }
    else set_normal("血糖在常用参考范围内", "继续保持规律饮食并按要求监测");
    return;
  }
  if (type == "heart_rate") {
    const double value = data.get("heart_rate", 0).asDouble();
    if (value < 45.0 || value > 130.0) { answer.status = "attention"; answer.level = 2; answer.description = "心率异常"; answer.needs_attention = true; answer.advice = {"休息后复测；如伴明显不适请及时就医"}; }
    else if (value < 60.0 || value > 100.0) { answer.status = value < 60.0 ? "low" : "elevated"; answer.level = 1; answer.description = "心率略偏离常见范围"; answer.advice = {"结合症状观察并复测"}; }
    else set_normal("心率记录正常", "继续观察");
    return;
  }
  if (type == "spo2") {
    const double value = data.get("value", 0).asDouble();
    if (value < 90.0) { answer.status = "critical"; answer.level = 5; answer.description = "血氧明显偏低"; answer.needs_attention = true; answer.advice = {"立即就医；如呼吸困难请拨打120"}; }
    else if (value < 92.0) { answer.status = "high"; answer.level = 3; answer.description = "血氧偏低"; answer.needs_attention = true; answer.advice = {"保持静息并复测，持续偏低请就医"}; }
    else set_normal("血氧在常用参考范围内", "继续观察");
    return;
  }
  if (type == "sleep") {
    const double hours = data.get("hours", 0).asDouble();
    if (hours < 7.0) { answer.status = "low"; answer.level = 2; answer.description = "睡眠时间不足"; answer.needs_attention = true; answer.advice = {"尽量保证7至9小时睡眠并规律作息"}; }
    else if (hours > 9.0) { answer.status = "elevated"; answer.level = 2; answer.description = "睡眠时间偏长"; answer.advice = {"保持规律作息并结合白天精神状态观察"}; }
    else set_normal("睡眠时长合适", "继续保持规律作息");
    return;
  }
  if (type == "weight" || type == "exercise" || type == "diet" || type == "medication") {
    set_normal(type == "weight" ? "体重已记录" : type == "exercise" ? "运动已记录" : type == "diet" ? "饮食信息已记录" : "用药信息已记录", "已记录该健康数据");
    return;
  }
  answer.success = false;
  answer.message = "不支持的指标类型";
}

}  // namespace

class HealthAnalysisCppNode final : public rclcpp::Node {
public:
  HealthAnalysisCppNode() : Node("health_analysis_node") {
    pub_ = create_publisher<Result>("/health_analysis_result", 10);
    asr_sub_ = create_subscription<String>("/asr_result", 10, [this](String::ConstSharedPtr message) {
      Parse::Response parsed; parse_text_impl(message->data, parsed);
      if (!parsed.success) return;
      Analyze::Response analyzed; analyze_impl(parsed.parsed_type, parsed.parsed_data_json, "{}", analyzed);
      if (!analyzed.success) return;
      Result result; result.type = parsed.parsed_type; result.status = analyzed.status;
      result.level = analyzed.level; result.description = analyzed.description;
      result.needs_attention = analyzed.needs_attention; result.advice = analyzed.advice;
      result.metrics_json = analyzed.metrics_json;
      result.followup_task_title = analyzed.followup_task_title;
      result.followup_task_category = analyzed.followup_task_category;
      result.followup_task_due_date = analyzed.followup_task_due_date;
      pub_->publish(result);
    });
    parse_ = create_service<Parse>("health_parse", [](const std::shared_ptr<Parse::Request> request,
      std::shared_ptr<Parse::Response> response) { parse_text_impl(request->text, *response); });
    analyze_ = create_service<Analyze>("health_analyze", [](const std::shared_ptr<Analyze::Request> request,
      std::shared_ptr<Analyze::Response> response) { analyze_impl(request->type, request->value_json, request->context_json, *response); });
    RCLCPP_INFO(get_logger(), "C++ health analysis ready");
  }
private:
  rclcpp::Publisher<Result>::SharedPtr pub_;
  rclcpp::Subscription<String>::SharedPtr asr_sub_;
  rclcpp::Service<Parse>::SharedPtr parse_;
  rclcpp::Service<Analyze>::SharedPtr analyze_;
};

int main(int argc, char **argv) {
  rclcpp::init(argc, argv);
  rclcpp::spin(std::make_shared<HealthAnalysisCppNode>());
  rclcpp::shutdown();
  return 0;
}
