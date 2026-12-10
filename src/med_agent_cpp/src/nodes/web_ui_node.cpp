#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <jsoncpp/json/json.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <unistd.h>
#include <arpa/inet.h>
#include <atomic>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <sstream>
#include <thread>
#include <vector>

using String = std_msgs::msg::String;
class WebUiCppNode final : public rclcpp::Node {
public:
  WebUiCppNode() : Node("web_ui_node") {
    declare_parameter("web_ui_host", "127.0.0.1"); declare_parameter("web_ui_port", 8080); declare_parameter("web_ui_password", "");
    // Declare every value present in med_agent_config.yaml.  In particular,
    // an empty YAML sequence has no inferred ROS parameter type unless the
    // C++ node declares it explicitly.
    declare_parameter("web_ui_ip_whitelist", std::vector<std::string>{});
    declare_parameter("camera_device", 0); declare_parameter("camera_width", 640); declare_parameter("camera_height", 480);
    declare_parameter("web_control_enabled", true); declare_parameter("web_control_ttl_sec", 30.0);
    declare_parameter("camera_enabled", true); declare_parameter("private_scene", "home");
    host_=get_parameter("web_ui_host").as_string(); port_=get_parameter("web_ui_port").as_int();
    text_sub_=create_subscription<String>("/text_response",10,[this](String::ConstSharedPtr m){lock();last_text_=m->data;unlock();});
    asr_sub_=create_subscription<String>("/asr_result",10,[this](String::ConstSharedPtr m){lock();last_asr_=m->data;unlock();});
    status_sub_=create_subscription<String>("/edge_agent_status",10,[this](String::ConstSharedPtr m){lock();status_=m->data;unlock();});
    route_sub_=create_subscription<String>("/edge_route_decision",10,[this](String::ConstSharedPtr m){lock();route_=m->data;unlock();});
    source_sub_=create_subscription<String>("/rag_sources",10,[this](String::ConstSharedPtr m){lock();sources_=m->data;unlock();});
    capture_sub_=create_subscription<String>("/capture_result",10,[this](String::ConstSharedPtr m){lock();capture_=m->data;unlock();});
    hitl_sub_=create_subscription<String>("/hitl_approval_request",10,[this](String::ConstSharedPtr m){lock();hitl_=m->data;unlock();});
    asr_pub_=create_publisher<String>("/asr_result",10); capture_pub_=create_publisher<String>("/capture_request",10); tts_ctl_pub_=create_publisher<String>("/tts_control",10); mic_pub_=create_publisher<String>("/microphone_control",10); hitl_pub_=create_publisher<String>("/hitl_approval",10); volume_pub_=create_publisher<String>("/tts_volume_control",10);
    server_thread_=std::thread([this]{serve();}); RCLCPP_INFO(get_logger(),"C++ web UI listening on %s:%d",host_.c_str(),port_);
  }
  ~WebUiCppNode(){running_=false; if(server_fd_>=0) close(server_fd_); if(server_thread_.joinable()) server_thread_.join();}
private:
  void lock(){mutex_.lock();} void unlock(){mutex_.unlock();}
  static std::string escape(const std::string &s){std::string o;for(char c:s){if(c=='"'||c=='\\')o+='\\';if(c=='\n')o+="\\n";else o+=c;}return o;}
  std::string json_state(){std::lock_guard<std::mutex> g(mutex_);Json::Value v;v["text_response"]=last_text_;v["asr_result"]=last_asr_;v["status"]=status_;v["route"]=route_;v["rag_sources"]=sources_;v["capture_result"]=capture_;v["hitl_pending"]=hitl_;return write(v);}
  static std::string write(const Json::Value &v){Json::StreamWriterBuilder b;b["emitUTF8"]=true;return Json::writeString(b,v);}
  static std::string body(const std::string &req){auto p=req.find("\r\n\r\n");return p==std::string::npos?"":req.substr(p+4);}
  void reply(int fd,int code,const std::string &type,const std::string &data){std::string status=code==200?"OK":(code==404?"Not Found":"Bad Request");std::ostringstream h;h<<"HTTP/1.1 "<<code<<" "<<status<<"\r\nContent-Type: "<<type<<"\r\nAccess-Control-Allow-Origin: *\r\nContent-Length: "<<data.size()<<"\r\nConnection: close\r\n\r\n"<<data;auto s=h.str();send(fd,s.data(),s.size(),0);}
  void handle(int fd,const std::string &req){std::istringstream line(req);std::string method,path,ver;line>>method>>path>>ver;auto b=body(req);if(method=="OPTIONS"){reply(fd,200,"text/plain","");return;}if(path=="/api/edge_state"||path=="/api/telemetry"||path=="/api/history"||path=="/api/analysis"){reply(fd,200,"application/json",json_state());return;}if(path=="/api/send"&&method=="POST"){Json::Value v;Json::CharReaderBuilder rb;std::string e;std::istringstream in(b);if(!Json::parseFromStream(rb,in,&v,&e)){reply(fd,400,"application/json","{\"error\":\"invalid json\"}");return;}asr_pub_->publish(String().set__data(v.get("text",v.get("message","")).asString()));reply(fd,200,"application/json","{\"ok\":true}");return;}if(path=="/api/capture"&&method=="POST"){capture_pub_->publish(String().set__data(b));reply(fd,200,"application/json","{\"ok\":true}");return;}if(path=="/api/speech/stop"&&method=="POST"){tts_ctl_pub_->publish(String().set__data("stop"));reply(fd,200,"application/json","{\"ok\":true}");return;}if(path=="/api/microphone/mute"&&method=="POST"){mic_pub_->publish(String().set__data(b.find("false")!=std::string::npos?"unmute":"mute"));reply(fd,200,"application/json","{\"ok\":true}");return;}if(path=="/api/tts/volume"&&method=="POST"){volume_pub_->publish(String().set__data(b));reply(fd,200,"application/json","{\"ok\":true}");return;}if(path=="/api/hitl/resolve"&&method=="POST"){hitl_pub_->publish(String().set__data(b));reply(fd,200,"application/json","{\"ok\":true}");return;}if(path=="/"||path=="/index.html"){std::string html="<!doctype html><meta charset='utf-8'><title>Med Agent</title><h1>Med Agent C++ control</h1><pre id='s'></pre><script>setInterval(()=>fetch('/api/edge_state').then(r=>r.json()).then(x=>s.textContent=JSON.stringify(x,null,2)),1000)</script>";reply(fd,200,"text/html; charset=utf-8",html);return;}reply(fd,404,"application/json","{\"error\":\"not found\"}");}
  void serve(){server_fd_=socket(AF_INET,SOCK_STREAM,0);if(server_fd_<0)return;int one=1;setsockopt(server_fd_,SOL_SOCKET,SO_REUSEADDR,&one,sizeof(one));sockaddr_in a{};a.sin_family=AF_INET;a.sin_port=htons(port_);a.sin_addr.s_addr=inet_addr(host_.c_str());if(bind(server_fd_,reinterpret_cast<sockaddr*>(&a),sizeof(a))<0||listen(server_fd_,8)<0)return;while(running_){int fd=accept(server_fd_,nullptr,nullptr);if(fd<0){if(running_)std::this_thread::sleep_for(std::chrono::milliseconds(10));continue;}std::string req;char buf[8192];ssize_t n=recv(fd,buf,sizeof(buf),0);if(n>0)req.assign(buf,n);handle(fd,req);close(fd);}}
  std::string host_,last_text_,last_asr_,status_,route_,sources_,capture_,hitl_;int port_=8080,server_fd_=-1;std::atomic<bool> running_{true};std::thread server_thread_;std::mutex mutex_;rclcpp::Subscription<String>::SharedPtr text_sub_,asr_sub_,status_sub_,route_sub_,source_sub_,capture_sub_,hitl_sub_;rclcpp::Publisher<String>::SharedPtr asr_pub_,capture_pub_,tts_ctl_pub_,mic_pub_,hitl_pub_,volume_pub_;
};
int main(int argc,char**argv){rclcpp::init(argc,argv);auto n=std::make_shared<WebUiCppNode>();rclcpp::spin(n);rclcpp::shutdown();return 0;}
