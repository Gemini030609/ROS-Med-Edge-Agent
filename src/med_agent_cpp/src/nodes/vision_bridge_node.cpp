#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <jsoncpp/json/json.h>
#include <curl/curl.h>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <cstdlib>

using String = std_msgs::msg::String;
namespace { size_t body_cb(char *p,size_t s,size_t n,void *u){static_cast<std::string*>(u)->append(p,s*n);return s*n;} std::string b64(const std::string &in){static const char*t="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";std::string o;for(size_t i=0;i<in.size();i+=3){unsigned a=(unsigned char)in[i],b=i+1<in.size()?(unsigned char)in[i+1]:0,c=i+2<in.size()?(unsigned char)in[i+2]:0;o+=t[a>>2];o+=t[((a&3)<<4)|(b>>4)];o+=i+1<in.size()?t[((b&15)<<2)|(c>>6)]:'=';o+=i+2<in.size()?t[c&63]:'=';}return o;} }

class VisionBridgeCppNode final : public rclcpp::Node {
public:
  VisionBridgeCppNode() : Node("vision_bridge_node") {
    declare_parameter("llm_host", "http://127.0.0.1:9099"); declare_parameter("llm_endpoint", "/v1/chat/completions"); declare_parameter("llm_model", "medgemma-vision"); declare_parameter("llm_timeout", 90.0); declare_parameter("skin_db_path", "");
    host_=get_parameter("llm_host").as_string(); endpoint_=get_parameter("llm_endpoint").as_string(); model_=get_parameter("llm_model").as_string(); timeout_=get_parameter("llm_timeout").as_double();
    db_=get_parameter("skin_db_path").as_string(); if(db_.empty()){std::string h=std::getenv("ROS_HOME")?std::getenv("ROS_HOME"):(std::string(std::getenv("HOME")?std::getenv("HOME"):".")+"/.ros");db_=h+"/med_agent_runtime/skin_records.jsonl";} std::filesystem::create_directories(std::filesystem::path(db_).parent_path());
    capture_sub_=create_subscription<String>("/capture_result",10,[this](String::ConstSharedPtr m){on_capture(m->data);}); analysis_pub_=create_publisher<String>("/vision_analysis_result",10); detail_pub_=create_publisher<String>("/speech_detail_available",10); tts_pub_=create_publisher<String>("/tts_text_input",10); done_pub_=create_publisher<String>("/task_done",10);
    RCLCPP_INFO(get_logger(),"C++ vision bridge ready: %s",(host_+endpoint_).c_str());
  }
private:
  static Json::StreamWriterBuilder writer(){Json::StreamWriterBuilder b;b["emitUTF8"]=true;return b;}
  void publish(const Json::Value &v){analysis_pub_->publish(String().set__data(Json::writeString(writer(),v)));}
  std::string infer(const std::string &path) {
    std::ifstream f(path,std::ios::binary); std::string bytes((std::istreambuf_iterator<char>(f)),{}); if(bytes.empty())return {};
    Json::Value body; body["model"]=model_;body["stream"]=false;body["temperature"]=0.0;body["max_tokens"]=384;Json::Value msg;msg["role"]="user";msg["content"]=Json::Value(Json::arrayValue);Json::Value tx;tx["type"]="text";tx["text"]="请仅描述图像中可观察到的皮肤外观，给出复拍或就医建议，不做疾病诊断。";msg["content"].append(tx);Json::Value im;im["type"]="image_url";im["image_url"]["url"]="data:image/jpeg;base64,"+b64(bytes);msg["content"].append(im);body["messages"].append(msg);std::string payload=Json::writeString(writer(),body),response;
    CURL*c=curl_easy_init();if(!c)return{};struct curl_slist*h=nullptr;h=curl_slist_append(h,"Content-Type: application/json");curl_easy_setopt(c,CURLOPT_URL,(host_+endpoint_).c_str());curl_easy_setopt(c,CURLOPT_POSTFIELDS,payload.c_str());curl_easy_setopt(c,CURLOPT_HTTPHEADER,h);curl_easy_setopt(c,CURLOPT_WRITEFUNCTION,body_cb);curl_easy_setopt(c,CURLOPT_WRITEDATA,&response);curl_easy_setopt(c,CURLOPT_CONNECTTIMEOUT,4L);curl_easy_setopt(c,CURLOPT_TIMEOUT,(long)timeout_);curl_easy_setopt(c,CURLOPT_NOSIGNAL,1L);auto code=curl_easy_perform(c);long http=0;curl_easy_getinfo(c,CURLINFO_RESPONSE_CODE,&http);curl_slist_free_all(h);curl_easy_cleanup(c);if(code!=CURLE_OK||http<200||http>=300)return{};Json::Value out;Json::CharReaderBuilder rb;std::string e;std::istringstream in(response);if(!Json::parseFromStream(rb,in,&out,&e))return{};return out["choices"][0]["message"]["content"].asString();
  }
  void on_capture(const std::string &payload){Json::Value r;Json::CharReaderBuilder rb;std::string e;std::istringstream in(payload);if(!Json::parseFromStream(rb,in,&r,&e)){Json::Value v;v["status"]="error";v["message"]="invalid capture result";publish(v);return;}if(r.get("status","").asString()!="ok"){publish(r);tts_pub_->publish(String().set__data(r.get("message","capture failed").asString()));done_pub_->publish(String().set__data("done"));return;}const std::string path=r.get("path","").asString();std::string answer=infer(path);if(answer.empty())answer="已完成图像采集。请结合皮肤颜色、形状和变化继续观察；如出现快速增大、出血、溃疡或明显疼痛，请尽快就医。";Json::Value out;out["status"]="ok";out["image_usable"]=true;out["description"]=answer;out["risk_level"]="unassessed";out["path"]=path;out["timestamp"]=r.get("timestamp",0);publish(out);detail_pub_->publish(String().set__data(answer));tts_pub_->publish(String().set__data(answer));done_pub_->publish(String().set__data("done"));std::ofstream log(db_,std::ios::app);log<<Json::writeString(writer(),out)<<"\n";}
  std::string host_,endpoint_,model_,db_;double timeout_;rclcpp::Subscription<String>::SharedPtr capture_sub_;rclcpp::Publisher<String>::SharedPtr analysis_pub_,detail_pub_,tts_pub_,done_pub_;
};
int main(int argc,char**argv){curl_global_init(CURL_GLOBAL_DEFAULT);rclcpp::init(argc,argv);rclcpp::spin(std::make_shared<VisionBridgeCppNode>());rclcpp::shutdown();curl_global_cleanup();return 0;}
