#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <std_srvs/srv/trigger.hpp>
#include <interfaces/msg/health_analysis_result.hpp>
#include <jsoncpp/json/json.h>
#include <chrono>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <vector>

using String = std_msgs::msg::String;
using Health = interfaces::msg::HealthAnalysisResult;
using Trigger = std_srvs::srv::Trigger;

class ReminderCppNode final : public rclcpp::Node {
public:
  ReminderCppNode() : Node("reminder_node") {
    declare_parameter("reminder_file", "");
    auto path = get_parameter("reminder_file").as_string();
    if (path.empty()) {
      std::string home = std::getenv("ROS_HOME") ? std::getenv("ROS_HOME") :
                         (std::string(std::getenv("HOME") ? std::getenv("HOME") : ".") + "/.ros");
      path = home + "/med_agent_runtime/reminders.jsonl";
    }
    path_ = path;
    std::filesystem::create_directories(std::filesystem::path(path_).parent_path());
    health_sub_ = create_subscription<Health>("/health_analysis_result", 10,
      [this](Health::ConstSharedPtr msg) { on_health(*msg); });
    text_pub_ = create_publisher<String>("/text_response", 10);
    tts_pub_ = create_publisher<String>("/tts_text_input", 10);
    check_srv_ = create_service<Trigger>("/check_reminders",
      [this](const std::shared_ptr<Trigger::Request>, std::shared_ptr<Trigger::Response> r) {
        const auto text = due_text();
        if (!text.empty()) { text_pub_->publish(String().set__data(text)); tts_pub_->publish(String().set__data(text));
          r->success = true; r->message = "Reminders checked and published"; }
        else { r->success = true; r->message = "No active reminders"; }
      });
    RCLCPP_INFO(get_logger(), "C++ reminder node ready: %s", path_.c_str());
  }
private:
  static std::string today(int offset = 0) {
    auto t = std::time(nullptr) + offset * 86400; std::tm tm{};
#ifdef _WIN32
    localtime_s(&tm, &t);
#else
    localtime_r(&t, &tm);
#endif
    char buf[16]; std::strftime(buf, sizeof(buf), "%Y-%m-%d", &tm); return buf;
  }
  void on_health(const Health &m) {
    if (!m.needs_attention || m.followup_task_title.empty()) return;
    Json::Value v; v["title"] = m.followup_task_title; v["category"] = m.followup_task_category.empty() ? "follow_up" : m.followup_task_category;
    v["due_date"] = m.followup_task_due_date.empty() ? today(1) : m.followup_task_due_date; v["done"] = false;
    std::ofstream out(path_, std::ios::app); out << Json::writeString(Json::StreamWriterBuilder(), v) << "\n";
  }
  std::string due_text() const {
    std::ifstream in(path_); std::string line; std::vector<std::string> due;
    while (std::getline(in, line)) { Json::Value v; Json::CharReaderBuilder b; std::string e; std::istringstream ss(line); if (!Json::parseFromStream(b, ss, &v, &e)) continue;
      if (!v.get("done", false).asBool() && v.get("due_date", "").asString() <= today(1)) due.push_back(v.get("title", "").asString()); }
    if (due.empty()) return {}; std::ostringstream out; out << "您有待办提醒：\n"; for (size_t i=0;i<due.size() && i<10;i++) out << "- " << due[i] << "\n"; return out.str();
  }
  std::string path_; rclcpp::Subscription<Health>::SharedPtr health_sub_; rclcpp::Publisher<String>::SharedPtr text_pub_, tts_pub_; rclcpp::Service<Trigger>::SharedPtr check_srv_;
};
int main(int argc, char **argv) { rclcpp::init(argc, argv); rclcpp::spin(std::make_shared<ReminderCppNode>()); rclcpp::shutdown(); return 0; }
