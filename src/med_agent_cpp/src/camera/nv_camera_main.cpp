/// @file nv_camera_main.cpp — NV Camera ROS2 节点入口

#include "med_agent_cpp/camera/nv_camera.h"
#include <rclcpp/rclcpp.hpp>
#include <thread>
#include <csignal>
#include <atomic>

int main(int argc, char* argv[]) {
    rclcpp::init(argc, argv);

    // Create the camera node + start capture
    auto node = std::make_shared<med_agent_cpp::NvCameraRosNode>();

    int dev = 0, w = 640, h = 480, fps = 15;
    if (!node->start(dev, w, h, fps)) {
        RCLCPP_ERROR(rclcpp::get_logger("nv_camera"), "NvCamera: start failed");
        return 1;
    }

    RCLCPP_INFO(rclcpp::get_logger("nv_camera"),
        "📷 NV Camera running: %dx%d@%d fps → /camera/image_raw + /camera/image_info",
        w, h, fps);

    // Camera runs in its own GStreamer thread; main thread just keeps ROS alive
    while (rclcpp::ok() && node->running())
        std::this_thread::sleep_for(std::chrono::milliseconds(500));

    node->stop();
    rclcpp::shutdown();
    return 0;
}
