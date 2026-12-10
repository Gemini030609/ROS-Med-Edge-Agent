#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <jsoncpp/json/json.h>
#include <opencv2/opencv.hpp>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <chrono>
#include <ctime>
#include <iomanip>
#include <vector>

using String = std_msgs::msg::String;

class ImageCaptureCppNode final : public rclcpp::Node {
public:
  ImageCaptureCppNode() : Node("image_capture_node") {
    declare_parameter("camera_device", 0); declare_parameter("capture_width", 1280); declare_parameter("capture_height", 720);
    declare_parameter("capture_count", 3); declare_parameter("jpeg_quality", 85); declare_parameter("output_dir", "/tmp/skin_captures");
    declare_parameter("min_brightness", 25.0); declare_parameter("max_dark_fraction", 0.9); declare_parameter("min_sharpness", 10.0);
    device_ = get_parameter("camera_device").as_int(); width_ = get_parameter("capture_width").as_int(); height_ = get_parameter("capture_height").as_int();
    count_ = get_parameter("capture_count").as_int(); quality_ = get_parameter("jpeg_quality").as_int(); out_dir_ = get_parameter("output_dir").as_string();
    min_brightness_ = get_parameter("min_brightness").as_double(); max_dark_ = get_parameter("max_dark_fraction").as_double(); min_sharpness_ = get_parameter("min_sharpness").as_double();
    std::filesystem::create_directories(out_dir_);
    request_sub_ = create_subscription<String>("/capture_request", 10, [this](String::ConstSharedPtr m){ capture(m->data); });
    result_pub_ = create_publisher<String>("/capture_result", 10); preview_pub_ = create_publisher<String>("/capture_preview", 10); tts_pub_ = create_publisher<String>("/tts_text_input", 10);
    RCLCPP_INFO(get_logger(), "C++ image capture ready: %dx%d", width_, height_);
  }
private:
  static std::string stamp() { const auto now = std::chrono::system_clock::now(); const auto t = std::chrono::system_clock::to_time_t(now); std::tm tm{}; localtime_r(&t, &tm); std::ostringstream s; s << std::put_time(&tm, "%Y%m%d_%H%M%S"); return s.str(); }
  static Json::StreamWriterBuilder writer() { Json::StreamWriterBuilder b; b["emitUTF8"] = true; return b; }
  void error(const std::string &message) { Json::Value v; v["status"]="error"; v["message"] = message; result_pub_->publish(String().set__data(Json::writeString(writer(), v))); tts_pub_->publish(String().set__data(message)); }
  bool load_frame(const Json::Value &req, cv::Mat &frame) {
    const auto source = req.get("source_path", "").asString();
    if (!source.empty()) { frame = cv::imread(source, cv::IMREAD_COLOR); return !frame.empty(); }
    cv::VideoCapture cap;
    std::string pipeline = "nvarguscamerasrc sensor-id=" + std::to_string(device_) + " ! video/x-raw(memory:NVMM),width=" + std::to_string(width_) + ",height=" + std::to_string(height_) + ",format=NV12 ! nvvidconv ! video/x-raw,format=BGR ! appsink drop=1";
    cap.open(pipeline, cv::CAP_GSTREAMER);
    if (!cap.isOpened()) cap.open(device_, cv::CAP_V4L2);
    if (!cap.isOpened()) cap.open(device_);
    if (!cap.isOpened()) return false;
    cap.set(cv::CAP_PROP_FRAME_WIDTH, width_); cap.set(cv::CAP_PROP_FRAME_HEIGHT, height_);
    for (int i=0;i<8;i++) cap.grab(); bool ok = cap.read(frame); cap.release(); return ok && !frame.empty();
  }
  void metrics(const cv::Mat &frame, double &sharp, double &bright, double &dark) const { cv::Mat gray; cv::cvtColor(frame, gray, cv::COLOR_BGR2GRAY); cv::Mat lap; cv::Laplacian(gray, lap, CV_64F); cv::Scalar mean,stddev; cv::meanStdDev(lap,mean,stddev); sharp=stddev[0]*stddev[0]; bright=cv::mean(gray)[0]; dark=static_cast<double>(cv::countNonZero(gray < 25))/static_cast<double>(gray.total()); }
  std::string encode(const cv::Mat &frame) const { std::vector<uchar> data; cv::imencode(".jpg", frame, data, {cv::IMWRITE_JPEG_QUALITY,65}); static const char *hex="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"; std::string out; for(size_t i=0;i<data.size();i+=3){ unsigned a=data[i], b=i+1<data.size()?data[i+1]:0, c=i+2<data.size()?data[i+2]:0; out += hex[(a>>2)&63]; out += hex[((a&3)<<4)|((b>>4)&15)]; out += i+1<data.size()?hex[((b&15)<<2)|(c>>6)]:'='; out += i+2<data.size()?hex[c&63]:'='; } return out; }
  void capture(const std::string &payload) {
    Json::Value req; Json::CharReaderBuilder rb; std::string e; std::istringstream in(payload); if (!Json::parseFromStream(rb,in,&req,&e) || !req.isObject()) { req["action"]="capture"; }
    const std::string part=req.get("body_part","unknown").asString(); if(req.get("action","").asString()=="preview"){ cv::Mat f; if(!load_frame(req,f)){error("camera unavailable");return;} double s,b,d;metrics(f,s,b,d); Json::Value v;v["status"]="ok";v["body_part"]=part;v["usable"]=s>=min_sharpness_&&b>=min_brightness_&&d<=max_dark_;v["sharpness_score"]=s;v["brightness_score"]=b;v["dark_fraction"]=d;v["image"]=encode(f);preview_pub_->publish(String().set__data(Json::writeString(writer(),v)));return; }
    cv::Mat f; if(!load_frame(req,f)){error("camera unavailable; provide source_path for simulation");return;} double sharp,bright,dark;metrics(f,sharp,bright,dark);
    if(bright<min_brightness_||dark>max_dark_){error("image too dark; please improve lighting");return;} if(sharp<min_sharpness_){error("image blurred; keep device steady");return;}
    const std::string path=out_dir_+"/skin_"+stamp()+".jpg"; if(!cv::imwrite(path,f,{cv::IMWRITE_JPEG_QUALITY,quality_})){error("failed to save image");return;}
    Json::Value v; v["status"]="ok";v["path"]=path;v["timestamp"]=static_cast<Json::Int64>(std::time(nullptr));v["body_part"]=part;v["user_query"]=req.get("user_query","");v["sharpness_score"]=sharp;v["brightness_score"]=bright;v["dark_fraction"]=dark;v["width"]=f.cols;v["height"]=f.rows; result_pub_->publish(String().set__data(Json::writeString(writer(),v)));
  }
  int device_,width_,height_,count_,quality_; double min_brightness_,max_dark_,min_sharpness_; std::string out_dir_; rclcpp::Subscription<String>::SharedPtr request_sub_; rclcpp::Publisher<String>::SharedPtr result_pub_,preview_pub_,tts_pub_;
};
int main(int argc,char**argv){rclcpp::init(argc,argv);rclcpp::spin(std::make_shared<ImageCaptureCppNode>());rclcpp::shutdown();return 0;}
