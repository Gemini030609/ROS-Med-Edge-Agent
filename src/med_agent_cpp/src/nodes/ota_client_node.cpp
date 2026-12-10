#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <interfaces/srv/kb_switch.hpp>
#include <jsoncpp/json/json.h>
#include <curl/curl.h>
#include <openssl/sha.h>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <mutex>
#include <regex>
#include <sstream>
#include <thread>
#include <cstdlib>
#include <ctime>

namespace fs = std::filesystem;
using String = std_msgs::msg::String;
using KBSwitch = interfaces::srv::KBSwitch;

namespace {
size_t write_file(char *ptr, size_t size, size_t count, void *opaque) {
  auto *file = static_cast<std::ofstream *>(opaque); file->write(ptr, static_cast<std::streamsize>(size * count)); return size * count;
}
size_t write_body(char *ptr, size_t size, size_t count, void *opaque) { static_cast<std::string *>(opaque)->append(ptr, size * count); return size * count; }
std::string quote(const std::string &s) { std::string out="'"; for (char c:s) { if(c=='\'') out += "'\\''"; else out += c; } return out+"'"; }
bool safe_member(const std::string &name) { if(name.empty()||name[0]=='/'||name.find('\\')!=std::string::npos) return false; std::stringstream ss(name); std::string part; while(std::getline(ss,part,'/')) if(part.empty()||part=="."||part=="..") return false; return true; }
std::string sha256(const fs::path &path) { std::ifstream in(path,std::ios::binary); if(!in)return{}; SHA256_CTX ctx; SHA256_Init(&ctx); char buf[1<<20]; while(in){in.read(buf,sizeof(buf));auto n=in.gcount();if(n>0)SHA256_Update(&ctx,buf,static_cast<size_t>(n));} unsigned char digest[SHA256_DIGEST_LENGTH];SHA256_Final(digest,&ctx);std::ostringstream out;out<<std::hex<<std::setfill('0');for(auto c:digest)out<<std::setw(2)<<(int)c;return out.str(); }
}

class OtaClientCppNode final : public rclcpp::Node {
public:
  OtaClientCppNode() : Node("ota_client_node") {
    const std::string home = std::getenv("ROS_HOME") ? std::getenv("ROS_HOME") : (std::string(std::getenv("HOME") ? std::getenv("HOME") : ".") + "/.ros");
    declare_parameter("cloud_base_url", "https://your-server.com"); declare_parameter("poll_interval_hours", 6.0); declare_parameter("max_retries", 3); declare_parameter("active_path", home+"/med_agent_runtime/rag_active"); declare_parameter("staging_path", home+"/med_agent_runtime/rag_staging"); declare_parameter("local_config_path", home+"/med_agent_runtime/ota_state.json"); declare_parameter("enabled", true); declare_parameter("jwt_token", "");
    base_=get_parameter("cloud_base_url").as_string(); interval_=std::max(60.0,get_parameter("poll_interval_hours").as_double()*3600.0); retries_=std::max<int64_t>(1,get_parameter("max_retries").as_int()); active_=get_parameter("active_path").as_string(); staging_=get_parameter("staging_path").as_string(); state_=get_parameter("local_config_path").as_string(); token_=get_parameter("jwt_token").as_string();
    fs::create_directories(staging_); switch_client_=create_client<KBSwitch>("/rag_manager/switch");
    if(get_parameter("enabled").as_bool()) { first_=create_wall_timer(std::chrono::seconds(10),[this]{first_check();}); } else RCLCPP_INFO(get_logger(),"C++ OTA disabled");
    RCLCPP_INFO(get_logger(),"C++ OTA ready: %s",base_.c_str());
  }
private:
  void first_check(){first_->cancel(); poll(); timer_=create_wall_timer(std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::duration<double>(interval_)),[this]{poll();});}
  void poll(){std::lock_guard<std::mutex> g(lock_); if(running_)return; running_=true; std::thread([this]{worker();}).detach();}
  bool get_latest(Json::Value &out){CURL*c=curl_easy_init();if(!c)return false;std::string body;auto h=static_cast<curl_slist*>(nullptr);h=curl_slist_append(h,"User-Agent: MedAgent-OTA/1.0");if(!token_.empty()){std::string x="Authorization: Bearer "+token_;h=curl_slist_append(h,x.c_str());}std::string url=base_+"/api/v1/rag/latest";curl_easy_setopt(c,CURLOPT_URL,url.c_str());curl_easy_setopt(c,CURLOPT_HTTPHEADER,h);curl_easy_setopt(c,CURLOPT_WRITEFUNCTION,write_body);curl_easy_setopt(c,CURLOPT_WRITEDATA,&body);curl_easy_setopt(c,CURLOPT_CONNECTTIMEOUT,10L);curl_easy_setopt(c,CURLOPT_TIMEOUT,60L);curl_easy_setopt(c,CURLOPT_NOSIGNAL,1L);auto rc=curl_easy_perform(c);long status=0;curl_easy_getinfo(c,CURLINFO_RESPONSE_CODE,&status);curl_slist_free_all(h);curl_easy_cleanup(c);if(rc!=CURLE_OK||status<200||status>=300)return false;Json::CharReaderBuilder b;std::string e;std::istringstream in(body);return Json::parseFromStream(b,in,&out,&e)&&out.isObject();}
  bool download(const std::string &url,const fs::path &path){for(int i=0;i<retries_;++i){std::ofstream out(path,std::ios::binary|std::ios::trunc);if(!out)return false;CURL*c=curl_easy_init();if(!c)return false;curl_easy_setopt(c,CURLOPT_URL,url.c_str());curl_easy_setopt(c,CURLOPT_FOLLOWLOCATION,1L);curl_easy_setopt(c,CURLOPT_WRITEFUNCTION,write_file);curl_easy_setopt(c,CURLOPT_WRITEDATA,&out);curl_easy_setopt(c,CURLOPT_CONNECTTIMEOUT,10L);curl_easy_setopt(c,CURLOPT_TIMEOUT,600L);curl_easy_setopt(c,CURLOPT_NOSIGNAL,1L);auto rc=curl_easy_perform(c);long status=0;curl_easy_getinfo(c,CURLINFO_RESPONSE_CODE,&status);curl_easy_cleanup(c);out.close();if(rc==CURLE_OK&&status>=200&&status<300)return true;std::this_thread::sleep_for(std::chrono::seconds(1+i));}return false;}
  bool extract_safe(const fs::path &archive,const fs::path &dest){const std::string list="tar -tzf "+quote(archive.string());FILE*p=popen(list.c_str(),"r");if(!p)return false;char buf[4096];bool good=true;while(fgets(buf,sizeof(buf),p)){std::string name(buf);while(!name.empty()&&(name.back()=='\n'||name.back()=='\r'))name.pop_back();if(!safe_member(name)){good=false;break;}}pclose(p);if(!good)return false;fs::create_directories(dest);const std::string cmd="tar -xzf "+quote(archive.string())+" -C "+quote(dest.string());return std::system(cmd.c_str())==0;}
  void worker(){
    struct Reset { bool &flag; ~Reset(){flag=false;} } reset{running_};
    try {
      Json::Value latest; if(!get_latest(latest)) return;
      const auto remote=latest.get("version","").asString(); if(remote.empty() || !std::regex_match(remote,std::regex("[A-Za-z0-9_.-]{1,64}"))) return;
      Json::Value st; {std::ifstream in(state_);Json::CharReaderBuilder b;std::string e;Json::parseFromStream(b,in,&st,&e);}
      if(st.get("rag_version","0.0").asString()==remote)return;
      const auto url=latest.get("url","").asString(); const auto hash=latest.get("sha256",latest.get("checksum","")).asString();
      if(url.empty()||!std::regex_match(hash,std::regex("[0-9a-fA-F]{64}"))){RCLCPP_ERROR(get_logger(),"OTA manifest requires url and SHA256");return;}
      const fs::path archive=fs::path(staging_)/("package_"+remote+".tar.gz"); if(!download(url,archive)||sha256(archive)!=hash){RCLCPP_ERROR(get_logger(),"OTA download/checksum failed");return;}
      const fs::path candidate=fs::path(staging_)/("kb_"+remote); std::error_code ec; fs::remove_all(candidate,ec); if(!extract_safe(archive,candidate)){RCLCPP_ERROR(get_logger(),"OTA archive rejected or extraction failed");return;}
      if(!fs::exists(candidate/"metadata.yaml")){RCLCPP_ERROR(get_logger(),"OTA metadata.yaml missing");return;} if(!switch_client_->wait_for_service(std::chrono::seconds(5)))return;
      auto req=std::make_shared<KBSwitch::Request>();req->new_kb_path=fs::absolute(candidate).string();auto future=switch_client_->async_send_request(req);
      if(rclcpp::spin_until_future_complete(get_node_base_interface(),future,std::chrono::seconds(60))!=rclcpp::FutureReturnCode::SUCCESS)return;auto response=future.get();if(!response->success){RCLCPP_ERROR(get_logger(),"RAG switch rejected: %s",response->message.c_str());return;}
      st["rag_version"]=remote;st["last_upgrade"]=std::to_string(std::time(nullptr));std::ofstream out(state_);out<<Json::writeString(Json::StreamWriterBuilder(),st);RCLCPP_INFO(get_logger(),"OTA switched to %s",remote.c_str());
    } catch(const std::exception&e){RCLCPP_ERROR(get_logger(),"OTA error: %s",e.what());}
  }
  std::string base_,active_,staging_,state_,token_;double interval_;int64_t retries_;std::mutex lock_;bool running_=false;rclcpp::TimerBase::SharedPtr first_,timer_;rclcpp::Client<KBSwitch>::SharedPtr switch_client_;
};
int main(int argc,char**argv){curl_global_init(CURL_GLOBAL_DEFAULT);rclcpp::init(argc,argv);rclcpp::spin(std::make_shared<OtaClientCppNode>());rclcpp::shutdown();curl_global_cleanup();return 0;}
