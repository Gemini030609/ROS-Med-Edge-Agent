#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <jsoncpp/json/json.h>
#include <atomic>
#include <cstdlib>
#include <filesystem>
#include <mutex>
#include <string>
#include <thread>

using String = std_msgs::msg::String;
namespace fs = std::filesystem;

class TtsCppNode final : public rclcpp::Node {
public:
  TtsCppNode() : Node("tts_node") {
    declare_parameter("piper_command", "piper");
    declare_parameter("tts_model_path", "");
    declare_parameter("tts_config_path", "");
    declare_parameter("output_device", "");
    declare_parameter("output_dir", std::string(std::getenv("ROS_HOME") ? std::getenv("ROS_HOME") : ".") + "/med_agent_runtime/audio");
    piper_ = get_parameter("piper_command").as_string(); model_ = get_parameter("tts_model_path").as_string(); config_ = get_parameter("tts_config_path").as_string();
    if(model_.empty()) { if(const char* env=std::getenv("MED_AGENT_TTS_MODEL")) model_=env; }
    if(piper_=="piper"){
      if(const char* ws=std::getenv("MED_AGENT_WS")){
        const auto candidate=fs::path(ws)/"med-agent/bin/piper";
        if(fs::is_regular_file(candidate)) piper_=candidate.string();
      }
    }
    if(model_.empty()){
      if(const char* ws=std::getenv("MED_AGENT_WS")){
        const auto candidate=fs::path(ws)/"src/med_agent/MODELS/tts/zh/zh_CN-huayan-medium.onnx";
        if(fs::is_regular_file(candidate)) model_=candidate.string();
      }
    }
    if(config_.empty() && !model_.empty() && fs::is_regular_file(model_+".json")) config_=model_+".json";
    output_device_ = get_parameter("output_device").as_string(); output_dir_ = get_parameter("output_dir").as_string(); fs::create_directories(output_dir_);
    done_pub_ = create_publisher<String>("/tts_playback_done", 10); turn_done_pub_ = create_publisher<String>("/tts_turn_playback_done", 10);
    pause_pub_ = create_publisher<String>("/tts_pause_state", rclcpp::QoS(1).transient_local()); volume_pub_ = create_publisher<String>("/tts_volume_state", rclcpp::QoS(1).transient_local()); volume_pub_->publish(String().set__data("100"));
    text_sub_ = create_subscription<String>("/tts_text_input", 10, [this](String::ConstSharedPtr m){ speak(m->data, true); });
    sentence_sub_ = create_subscription<String>("/tts_sentence_input", 20, [this](String::ConstSharedPtr m){ on_sentence(m->data); });
    control_sub_ = create_subscription<String>("/tts_control", 10, [this](String::ConstSharedPtr m){ if(m->data=="stop") stop(); });
    volume_sub_ = create_subscription<String>("/tts_volume_control", 10, [this](String::ConstSharedPtr m){ volume_pub_->publish(*m); });
    RCLCPP_INFO(get_logger(), "C++ Piper TTS node ready; model=%s", model_.empty()?"none":model_.c_str());
  }
private:
  static std::string shell_quote(const std::string& s) { std::string out="'"; for(char c:s) { if(c=='\'') out += "'\\''"; else out += c; } return out+"'"; }
  void on_sentence(const std::string &s) {
    if(s.rfind("__STREAM_START__:",0)==0){generation_++;pending_=0;stream_ended_=false;turn_=s.substr(std::string("__STREAM_START__:").size());return;}
    if(s.rfind("__STREAM_END__:",0)==0){turn_=s.substr(std::string("__STREAM_END__:").size());stream_ended_=true;if(pending_.load()==0)publish_turn("done",turn_);return;}
    if(s.rfind("__STREAM_STOP__:",0)==0){stop();return;} speak(s, false);
  }
  void stop(){generation_++; pause_pub_->publish(String().set__data("stop")); if(!turn_.empty()){Json::Value v;v["status"]="stopped";v["turn_id"]=turn_;turn_done_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(),v)));} }
  void publish_turn(const std::string &status,const std::string &id){if(id.empty())return;Json::Value v;v["status"]=status;v["turn_id"]=id;turn_done_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(),v)));}
  void complete_sentence(uint64_t g){if(g!=generation_.load())return;if(pending_.load()==0)return;const auto left=--pending_;if(left==0&&stream_ended_)publish_turn("done",turn_);}
  void speak(const std::string &text, bool new_turn){ if(text.empty())return; const auto g=new_turn?++generation_:generation_.load(); const auto path=(fs::path(output_dir_)/("tts_"+std::to_string(g)+".wav")).string();
    if(!new_turn)++pending_;
    std::thread([this,text,g,path]{
      std::lock_guard<std::mutex> playback(playback_mutex_);
      if(generation_.load()!=g)return;
      if(model_.empty()) { RCLCPP_WARN(this->get_logger(), "tts_model_path is empty; dry-run completion"); if(generation_.load()==g)done_pub_->publish(String().set__data("done")); complete_sentence(g); return; }
      std::string cmd=piper_+" --model "+shell_quote(model_); if(!config_.empty())cmd+=" --config "+shell_quote(config_); cmd+=" --output_file "+shell_quote(path)+" <<< "+shell_quote(text);
      int rc=std::system(("bash -c "+shell_quote(cmd)).c_str()); if(rc!=0||generation_.load()!=g){complete_sentence(g);return;}
      std::string play;
      if(const char* player=std::getenv("MED_AGENT_TTS_PLAYER")) play=std::string(player)+" "+shell_quote(path);
      else play="paplay "+shell_quote(path);
      if(!output_device_.empty())play+=" --device="+shell_quote(output_device_);
      std::system(("bash -c "+shell_quote(play)).c_str());
      if(generation_.load()==g)done_pub_->publish(String().set__data("done")); complete_sentence(g);
    }).detach(); }
  std::string piper_,model_,config_,output_device_,output_dir_,turn_; std::atomic<uint64_t> generation_{0};
  std::mutex playback_mutex_; std::atomic<size_t> pending_{0}; std::atomic<bool> stream_ended_{false}; rclcpp::Subscription<String>::SharedPtr text_sub_,sentence_sub_,control_sub_,volume_sub_; rclcpp::Publisher<String>::SharedPtr done_pub_,turn_done_pub_,pause_pub_,volume_pub_;
};
int main(int argc,char**argv){rclcpp::init(argc,argv);rclcpp::spin(std::make_shared<TtsCppNode>());rclcpp::shutdown();return 0;}
