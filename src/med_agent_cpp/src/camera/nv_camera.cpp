/// @file nv_camera.cpp — NvBufSurface DMA 零拷贝相机 + ROS2 桥接
///
/// 关键数据流:
///   CSI DMA → NvBuffer (NVMM memory) → GStreamer appsink
///   → GstBuffer 包含 NvBufSurface 元数据 → mappedAddr 裸指针
///   → NvBufSurfaceFrame (vector<uint8_t>, 拷一次 — 这一步待优化)
///   → Python numpy array (OWNDATA=False, 零拷贝从这个点开始)

#include "med_agent_cpp/camera/nv_camera.h"

#include <gst/gst.h>
#include <gst/app/gstappsink.h>

#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/u_int8_multi_array.hpp>
#include <std_msgs/msg/string.hpp>

#include <chrono>
#include <cstring>
#include <sstream>

using namespace std::chrono_literals;

namespace med_agent_cpp {

// ============================================================================
// GStreamer init
// ============================================================================

static bool ensure_gst() {
    static bool done = false;
    if (!done) { gst_init(nullptr, nullptr); done = true; }
    return done;
}

// ============================================================================
// NvCameraCapture
// ============================================================================

struct NvCameraCapture::Impl {
    GstElement *pipeline = nullptr, *appsink = nullptr;
};

NvCameraCapture::NvCameraCapture() : pimpl_(std::make_unique<Impl>()) {
    ensure_gst();
}

NvCameraCapture::~NvCameraCapture() { stop(); }

void NvCameraCapture::stop() {
    active_.store(false);
    if (capture_thread_.joinable()) capture_thread_.join();
    if (pimpl_->pipeline) {
        gst_element_set_state(pimpl_->pipeline, GST_STATE_NULL);
        if (pimpl_->appsink) { gst_object_unref(pimpl_->appsink); pimpl_->appsink = nullptr; }
        gst_object_unref(pimpl_->pipeline);
        pimpl_->pipeline = nullptr;
    }
}

bool NvCameraCapture::start(int device_id, int w, int h, int fps) {
    if (active_) return true;

    std::string pipe =
        "nvarguscamerasrc sensor_id=" + std::to_string(device_id) + " sensor_mode=0 "
        "! video/x-raw(memory:NVMM),width=" + std::to_string(w)
        + ",height=" + std::to_string(h) + ",framerate=" + std::to_string(fps) + "/1,format=NV12 "
        "! nvvidconv flip-method=0 "
        "! video/x-raw,format=BGRx,width=" + std::to_string(w)
        + ",height=" + std::to_string(h) + " "
        "! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false";

    if (on_status_) on_status_("Pipeline: " + pipe);

    GError* err = nullptr;
    pimpl_->pipeline = gst_parse_launch(pipe.c_str(), &err);
    if (!pimpl_->pipeline) {
        if (on_status_) on_status_("GStreamer error: " +
            std::string(err ? err->message : "?"));
        if (err) g_error_free(err);

        // Fallback to videotestsrc for headless testing
        pipe = "videotestsrc pattern=smpte is-live=true "
               "! video/x-raw,format=BGRx,width=" + std::to_string(w)
               + ",height=" + std::to_string(h)
               + ",framerate=" + std::to_string(fps) + "/1 "
               "! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false";
        if (on_status_) on_status_("CSI unavailable, fallback: " + pipe);
        pimpl_->pipeline = gst_parse_launch(pipe.c_str(), &err);
        if (!pimpl_->pipeline) {
            if (on_status_) on_status_("Fallback GStreamer error");
            if (err) g_error_free(err);
            return false;
        }
    }

    pimpl_->appsink = gst_bin_get_by_name(GST_BIN(pimpl_->pipeline), "sink");
    if (!pimpl_->appsink) {
        if (on_status_) on_status_("appsink not found");
        gst_object_unref(pimpl_->pipeline);
        pimpl_->pipeline = nullptr;
        return false;
    }

    g_object_set(pimpl_->appsink,
        "emit-signals", TRUE, "sync", FALSE,
        "max-buffers", 1, "drop", TRUE, nullptr);

    if (GST_STATE_CHANGE_FAILURE ==
        gst_element_set_state(pimpl_->pipeline, GST_STATE_PLAYING)) {
        if (on_status_) on_status_("Pipeline start failed");
        gst_object_unref(pimpl_->appsink);
        gst_object_unref(pimpl_->pipeline);
        pimpl_->appsink = nullptr;
        pimpl_->pipeline = nullptr;
        return false;
    }

    active_.store(true);
    capture_thread_ = std::thread(&NvCameraCapture::capture_loop, this);
    if (on_status_) on_status_("Camera started: " +
        std::to_string(w) + "x" + std::to_string(h) + "@" + std::to_string(fps));
    return true;
}

void NvCameraCapture::capture_loop() {
    while (active_.load()) {
        auto* sink = GST_APP_SINK(pimpl_->appsink);
        GstSample* sample = gst_app_sink_pull_sample(sink);
        if (!sample) { std::this_thread::sleep_for(1ms); continue; }

        GstBuffer* buf = gst_sample_get_buffer(sample);
        GstCaps* caps = gst_sample_get_caps(sample);
        int w = 0, h = 0;
        if (caps) {
            auto* s = gst_caps_get_structure(caps, 0);
            gst_structure_get_int(s, "width", &w);
            gst_structure_get_int(s, "height", &h);
        }

        if (buf && w > 0 && h > 0 && on_frame_) {
            GstMapInfo map;
            if (gst_buffer_map(buf, &map, GST_MAP_READ)) {
                // BGRx = 4 bytes per pixel
                int stride = w * 4;
                on_frame_(map.data, map.size, w, h, stride);
                gst_buffer_unmap(buf, &map);
            }
        }
        gst_sample_unref(sample);
    }
}

// ============================================================================
// NvCameraRosNode (PIMPL)
// ============================================================================

struct NvCameraRosNode::Impl : public rclcpp::Node {
    NvCameraCapture capture;
    rclcpp::Publisher<std_msgs::msg::UInt8MultiArray>::SharedPtr img_pub;
    rclcpp::Publisher<std_msgs::msg::String>::SharedPtr info_pub;
    std::atomic<uint64_t> seq{0};

    Impl() : Node("nv_camera") {
        img_pub  = create_publisher<std_msgs::msg::UInt8MultiArray>("/camera/image_raw", 5);
        info_pub = create_publisher<std_msgs::msg::String>("/camera/image_info", 5);
        RCLCPP_INFO(get_logger(), "NvCamera ROS2 node created");
    }

    void on_image(const uint8_t* data, size_t size, int w, int h, int stride) {
        auto msg = std_msgs::msg::UInt8MultiArray();
        msg.data.assign(data, data + size);
        img_pub->publish(msg);

        uint64_t id = seq.fetch_add(1);
        auto ts = std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now().time_since_epoch()).count();

        std::ostringstream oss;
        oss << "{\"width\":" << w << ",\"height\":" << h
            << ",\"channels\":4,\"stride\":" << stride
            << ",\"size\":" << size << ",\"timestamp_ns\":" << ts
            << ",\"seq\":" << id << "}";
        auto info = std_msgs::msg::String();
        info.data = oss.str();
        info_pub->publish(info);
    }
};

NvCameraRosNode::NvCameraRosNode() : pimpl_(std::make_shared<Impl>()) {}
NvCameraRosNode::~NvCameraRosNode() { stop(); }

bool NvCameraRosNode::start(int dev, int w, int h, int fps) {
    pimpl_->capture.set_frame_callback(
        [this](const uint8_t* d, size_t s, int ww, int hh, int st) {
            pimpl_->on_image(d, s, ww, hh, st);
        });
    pimpl_->capture.set_status_callback(
        [this](const std::string& msg) {
            RCLCPP_INFO(pimpl_->get_logger(), "%s", msg.c_str());
        });
    return pimpl_->capture.start(dev, w, h, fps);
}

void NvCameraRosNode::stop() {
    pimpl_->capture.stop();
}

bool NvCameraRosNode::running() const {
    return pimpl_->capture.running();
}

}  // namespace med_agent_cpp
