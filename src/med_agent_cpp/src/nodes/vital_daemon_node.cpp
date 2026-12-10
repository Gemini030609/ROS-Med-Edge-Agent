#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <interfaces/msg/health_analysis_result.hpp>
#include <jsoncpp/json/json.h>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#include <ctime>

using String = std_msgs::msg::String;
using Result = interfaces::msg::HealthAnalysisResult;

class VitalDaemonCppNode final : public rclcpp::Node {
public:
  VitalDaemonCppNode() : Node("vital_daemon") {
    declare_parameter("db_path", "");
    db_path_ = get_parameter("db_path").as_string();
    if (db_path_.empty()) { const std::string home = std::getenv("ROS_HOME") ? std::getenv("ROS_HOME") : (std::string(std::getenv("HOME") ? std::getenv("HOME") : ".") + "/.ros"); db_path_ = home + "/med_agent_runtime/vital_records.jsonl"; }
    std::filesystem::create_directories(std::filesystem::path(db_path_).parent_path());
    raw_sub_ = create_subscription<String>("/vital_sign_raw", 30, [this](String::ConstSharedPtr m){ on_raw(m->data); });
    result_pub_ = create_publisher<Result>("/vital_sign_stored", 10);
    status_pub_ = create_publisher<String>("/vital_sign_status", 10);
    RCLCPP_INFO(get_logger(), "C++ vital daemon ready: %s", db_path_.c_str());
  }
private:
  static bool finite_number(const Json::Value &v) { return v.isNumeric() && std::isfinite(v.asDouble()); }
  void on_raw(const std::string &raw) {
    Json::Value v; Json::CharReaderBuilder b; std::string e; std::istringstream ss(raw);
    if (!Json::parseFromStream(b, ss, &v, &e) || !v.isObject()) { RCLCPP_ERROR(get_logger(), "Invalid vital JSON"); return; }
    std::string type = v.get("metric_type", v.get("type", "")).asString(); Json::Value value = v.get("metric_value", v.get("value", Json::nullValue));
    if (type.empty() || value.isNull()) { RCLCPP_ERROR(get_logger(), "Vital requires metric_type and metric_value"); return; }
    std::string status = "normal"; int level = 0; bool attention = false;
    double x = value.isObject() ? value.get("value", 0).asDouble() : value.asDouble();
    if ((type == "spo2" && x < 92) || (type == "heart_rate" && (x < 45 || x > 130)) || (type == "glucose" && (x < 3.9 || x > 13.9))) { status = "attention"; level = 2; attention = true; }
    Json::Value row = v; row["analysis_status"] = status; row["analysis_level"] = level; row["needs_attention"] = attention; row["timestamp"] = static_cast<Json::Int64>(std::time(nullptr));
    std::ofstream out(db_path_, std::ios::app); out << Json::writeString(Json::StreamWriterBuilder(), row) << "\n";
    Result r; r.type = type; r.status = status; r.level = level; r.needs_attention = attention; r.description = attention ? "指标异常，建议复测并联系医生" : "指标已记录"; r.metrics_json = Json::writeString(Json::StreamWriterBuilder(), value); result_pub_->publish(r);
    Json::Value st; st["metric_type"] = type; st["status"] = status; status_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(), st)));
  }
  std::string db_path_; rclcpp::Subscription<String>::SharedPtr raw_sub_; rclcpp::Publisher<Result>::SharedPtr result_pub_; rclcpp::Publisher<String>::SharedPtr status_pub_;
};
int main(int argc, char **argv) { rclcpp::init(argc, argv); rclcpp::spin(std::make_shared<VitalDaemonCppNode>()); rclcpp::shutdown(); return 0; }
