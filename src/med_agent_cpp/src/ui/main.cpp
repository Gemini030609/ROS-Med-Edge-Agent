/// @file main.cpp — Med-Agent Qt5 Dashboard 入口

#include "med_agent_cpp/ui/med_agent_dashboard.h"

#include <QApplication>
#include <rclcpp/rclcpp.hpp>
#include <rclcpp/executors/single_threaded_executor.hpp>

int main(int argc, char* argv[]) {
    QApplication app(argc, argv);
    app.setApplicationName("Med-Agent Dashboard");

    rclcpp::init(argc, argv);

    auto dashboard = std::make_shared<med_agent_cpp::MedAgentDashboard>();
    dashboard->show();

    auto ros_node = std::make_shared<med_agent_cpp::MedAgentUIRosNode>(dashboard.get());

    std::atomic<bool> running{true};
    std::thread ros_thread([&]() {
        auto exec = rclcpp::executors::SingleThreadedExecutor();
        auto n = std::static_pointer_cast<rclcpp::Node>(ros_node->nodePtr());
        exec.add_node(n);
        while (running.load() && rclcpp::ok())
            exec.spin_some(std::chrono::milliseconds(50));
    });

    int exit_code = app.exec();

    running.store(false);
    if (ros_thread.joinable()) ros_thread.join();
    rclcpp::shutdown();
    return exit_code;
}
