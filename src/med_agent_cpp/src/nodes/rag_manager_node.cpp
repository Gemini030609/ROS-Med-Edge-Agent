#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <interfaces/srv/kb_switch.hpp>
#include <sqlite3.h>
#include <sys/statvfs.h>
#include <jsoncpp/json/json.h>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <regex>
#include <sstream>
#include <chrono>
#include <algorithm>
#include <vector>
#include <system_error>

namespace fs = std::filesystem;
using String = std_msgs::msg::String;
using KBSwitch = interfaces::srv::KBSwitch;

class RagManagerCppNode final : public rclcpp::Node {
public:
  RagManagerCppNode() : Node("rag_manager_node") {
    const auto home = std::string(std::getenv("ROS_HOME") ? std::getenv("ROS_HOME") : ".");
    declare_parameter("active_path", home + "/med_agent_runtime/rag_active");
    declare_parameter("staging_path", home + "/med_agent_runtime/rag_staging");
    declare_parameter("backup_dir", home + "/med_agent_runtime/rag_backups");
    declare_parameter("max_backups", 3);
    active_ = get_parameter("active_path").as_string();
    staging_ = get_parameter("staging_path").as_string();
    backups_ = get_parameter("backup_dir").as_string();
    max_backups_ = std::max<int64_t>(1, get_parameter("max_backups").as_int());
    fs::create_directories(staging_); fs::create_directories(backups_);
    status_pub_ = create_publisher<String>("/rag_manager/status", 10);
    switch_srv_ = create_service<KBSwitch>("rag_manager/switch",
      [this](const std::shared_ptr<KBSwitch::Request> req, std::shared_ptr<KBSwitch::Response> res){ switch_kb(req->new_kb_path, *res); });
    RCLCPP_INFO(get_logger(), "C++ RAG manager ready; active=%s", active_.c_str());
  }
private:
  static std::string version(const fs::path &root) {
    std::ifstream f(root / "metadata.yaml"); std::string line;
    while (std::getline(f,line)) { if (line.rfind("version:",0)==0) return line.substr(8); }
    return "unknown";
  }
  static bool valid(const fs::path &root, std::string &why) {
    if (!fs::is_directory(root)) { why="target is not a directory"; return false; }
    if (!fs::is_regular_file(root / "metadata.yaml")) { why="metadata.yaml missing"; return false; }
    std::ifstream f(root / "metadata.yaml"); std::string text((std::istreambuf_iterator<char>(f)),{});
    for (const auto &key : {"version:", "embedding_model:", "embedding_dimension:"})
      if (text.find(key)==std::string::npos) { why=std::string("metadata field missing: ")+key; return false; }
    std::smatch dim; if(!std::regex_search(text,dim,std::regex("embedding_dimension:\\s*([0-9]+)")) || dim[1]!="384") { why="embedding dimension must be 384"; return false; }
    const auto db=root/"index"/"milvus_lite.db";
    if(fs::exists(db)) {
      sqlite3 *conn=nullptr; if(sqlite3_open_v2(db.c_str(),&conn,SQLITE_OPEN_READONLY,nullptr)!=SQLITE_OK) { why="cannot open Milvus SQLite index"; if(conn)sqlite3_close(conn); return false; }
      sqlite3_stmt *stmt=nullptr; bool ok=sqlite3_prepare_v2(conn,"PRAGMA quick_check",-1,&stmt,nullptr)==SQLITE_OK && sqlite3_step(stmt)==SQLITE_ROW && std::string(reinterpret_cast<const char*>(sqlite3_column_text(stmt,0)))=="ok";
      if(stmt)sqlite3_finalize(stmt); stmt=nullptr;
      ok=ok && sqlite3_prepare_v2(conn,"SELECT COUNT(*) FROM sqlite_master WHERE type='table'",-1,&stmt,nullptr)==SQLITE_OK && sqlite3_step(stmt)==SQLITE_ROW && sqlite3_column_int(stmt,0)>0;
      if(stmt)sqlite3_finalize(stmt); sqlite3_close(conn); if(!ok){why="Milvus SQLite index integrity/schema check failed";return false;}
    }
    return true;
  }
  void status(const std::string &state, const std::string &path, const std::string &message="") {
    Json::Value v; v["status"]=state; v["path"]=path; v["message"]=message; v["version"]=version(path);
    status_pub_->publish(String().set__data(Json::writeString(Json::StreamWriterBuilder(),v)));
  }
  void switch_kb(const std::string &raw, KBSwitch::Response &res) {
    std::error_code ec; fs::path target=fs::absolute(raw,ec); std::string why;
    if (ec || raw.empty() || !fs::path(raw).is_absolute()) { res.success=false; res.message="KB target must be an absolute path"; return; }
    const auto active_real=fs::weakly_canonical(active_,ec); ec.clear(); const auto target_real=fs::weakly_canonical(target,ec);
    const auto active_text=active_real.string(), target_text=target_real.string();
    if (ec || target_text==active_text || target_text.rfind(active_text+"/",0)==0) { res.success=false; res.message="KB target must be independent of active path"; return; }
    if (!valid(target,why)) { res.success=false; res.message="pre-validation failed: "+why; return; }
    uintmax_t package_bytes=0; for(const auto &entry:fs::recursive_directory_iterator(target,ec)) if(entry.is_regular_file(ec)) package_bytes+=entry.file_size(ec);
    struct statvfs space{}; const auto active_parent=fs::path(active_).parent_path();
    if(statvfs(active_parent.c_str(),&space)==0 && static_cast<uint64_t>(space.f_bavail)*space.f_frsize < package_bytes*2) { res.success=false; res.message="insufficient free space for safe KB switch"; return; }
    fs::path parent=fs::path(active_).parent_path(); fs::create_directories(parent,ec);
    const auto stamp=std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
    fs::path tmp=parent/(fs::path(active_).filename().string()+".tmp-"+std::to_string(stamp));
    fs::path backup=fs::path(backups_)/("rag_backup_"+version(active_)+"_"+std::to_string(stamp));
    try {
      if (fs::exists(active_,ec) || fs::is_symlink(active_)) fs::rename(active_,backup,ec);
      if (ec) throw std::system_error(ec,"backup active KB");
      fs::create_directory_symlink(target,tmp,ec); if (ec) throw std::system_error(ec,"create KB link");
      fs::rename(tmp,active_,ec); if (ec) throw std::system_error(ec,"activate KB link");
      cleanup_backups(); status("switched",target.string()); res.success=true; res.message="switched to version "+version(target);
    } catch (const std::exception &e) {
      fs::remove(tmp,ec); if (!fs::exists(active_,ec) && fs::exists(backup,ec)) fs::rename(backup,active_,ec);
      res.success=false; res.message=e.what(); status("rollback",active_,e.what());
    }
  }
  void cleanup_backups() {
    std::vector<fs::directory_entry> dirs; std::error_code ec;
    for (const auto &e: fs::directory_iterator(backups_,ec)) if (e.is_directory()) dirs.push_back(e);
    std::sort(dirs.begin(),dirs.end(),[](auto&a,auto&b){return a.last_write_time()>b.last_write_time();});
    for (size_t i=static_cast<size_t>(max_backups_); i<dirs.size(); ++i) fs::remove_all(dirs[i],ec);
  }
  std::string active_,staging_,backups_; int64_t max_backups_;
  rclcpp::Publisher<String>::SharedPtr status_pub_; rclcpp::Service<KBSwitch>::SharedPtr switch_srv_;
};

int main(int argc,char**argv){rclcpp::init(argc,argv);rclcpp::spin(std::make_shared<RagManagerCppNode>());rclcpp::shutdown();return 0;}
