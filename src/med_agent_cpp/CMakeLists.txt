cmake_minimum_required(VERSION 3.16)
project(med_agent_cpp)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_AUTOMOC ON)
set(CMAKE_AUTORCC ON)
set(CMAKE_AUTOUIC ON)

# ---- ROS2 ----
find_package(ament_cmake REQUIRED)
find_package(rclcpp REQUIRED)
find_package(std_msgs REQUIRED)
find_package(std_srvs REQUIRED)
find_package(interfaces REQUIRED)
find_package(ament_index_cpp REQUIRED)
find_package(CURL REQUIRED)
find_package(SQLite3 REQUIRED)
find_package(OpenCV REQUIRED COMPONENTS core imgproc imgcodecs videoio)
find_package(OpenSSL REQUIRED)

# ---- PortAudio (跟随 sysroot, 交叉编译时自动指向目标机路径) ----
if(CMAKE_SYSROOT)
  set(PORTAUDIO_LIB "${CMAKE_SYSROOT}/usr/lib/aarch64-linux-gnu/libportaudio.so"
      CACHE FILEPATH "Path to PortAudio library")
  set(PORTAUDIO_INCLUDE "${CMAKE_SYSROOT}/usr/include"
      CACHE PATH "Path to PortAudio headers")
else()
  set(PORTAUDIO_LIB "/usr/lib/aarch64-linux-gnu/libportaudio.so"
      CACHE FILEPATH "Path to PortAudio library")
  set(PORTAUDIO_INCLUDE "/usr/include"
      CACHE PATH "Path to PortAudio headers")
endif()

# ---- Vosk ASR library (在 sysroot 内查找, 兼容交叉编译) ----
find_library(VOSK_LIB vosk
  HINTS ${VOSK_LIB_HINTS}
  PATHS /home/jetson/.local/lib/python3.10/site-packages/vosk
        /home/jetson/Desktop/med-agent_ws/med-agent/lib/python3.10/site-packages/vosk
  REQUIRED)
find_library(WEBRTC_AUDIO_LIB webrtc_audio_processing
  HINTS ${WEBRTC_LIB_HINTS}
  PATHS /usr/lib/aarch64-linux-gnu
  REQUIRED)

# ---- 可选模块: 依赖 JetPack / Qt 的节点, 交叉编译缺相应 sysroot 库时可关闭 ----
option(BUILD_NV_CAMERA "Build NVIDIA CSI camera node (requires JetPack NvBufSurface)" ON)
option(BUILD_DASHBOARD "Build Qt5 dashboard UI" ON)

# ---- ROS2 头文件 / typesupport 库 (跟随 sysroot, 不再写死 /opt/ros/humble) ----
find_path(ROS2_INCLUDE_DIR NAMES rclcpp/rclcpp.hpp
  HINTS ${CMAKE_SYSROOT}/opt/ros/humble/include
        ${CMAKE_SYSROOT}/opt/ros/humble/include/rclcpp
  REQUIRED)
find_path(STD_MSGS_INCLUDE_DIR NAMES std_msgs/msg/string.hpp
  HINTS ${CMAKE_SYSROOT}/opt/ros/humble/include/std_msgs
  REQUIRED)
find_library(STD_MSGS_TYPESUPPORT_LIB std_msgs__rosidl_typesupport_cpp
  HINTS ${CMAKE_SYSROOT}/opt/ros/humble/lib REQUIRED)
find_library(ROSIDL_TYPESUPPORT_LIB rosidl_typesupport_cpp
  HINTS ${CMAKE_SYSROOT}/opt/ros/humble/lib REQUIRED)
find_library(ROSIDL_RUNTIME_C_LIB rosidl_runtime_c
  HINTS ${CMAKE_SYSROOT}/opt/ros/humble/lib REQUIRED)

# ---- pybind11 ----
find_package(pybind11 REQUIRED)

# ---- Python3 ----
find_package(Python3 REQUIRED COMPONENTS Interpreter Development)

# ---- GStreamer (for Jetson CSI camera zero-copy) ----
find_package(PkgConfig REQUIRED)
pkg_check_modules(GSTREAMER REQUIRED gstreamer-1.0 gstreamer-app-1.0)
pkg_check_modules(WEBRTC_AP REQUIRED webrtc-audio-processing)

# ---- Qt5 ----
find_package(Qt5 REQUIRED COMPONENTS Widgets Core Gui)

# ---- jsoncpp ----
find_package(jsoncpp REQUIRED)

# ---- Core audio library ----
add_library(med_agent_cpp_core SHARED
  src/audio/audio_capture.cpp
  src/audio/noise_suppressor.cpp
  src/audio/audio_playback.cpp
  src/audio/vad_processor.cpp
  src/audio/alsa_mmap_player.cpp
  src/common/audio_types.cpp
  src/context/runtime_context.cpp
  src/context/tool_event_bus.cpp
  src/asr/vosk_engine.cpp
  src/camera/zero_copy_camera.cpp
)

target_include_directories(med_agent_cpp_core
  PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<INSTALL_INTERFACE:include/${PROJECT_NAME}>
  PRIVATE
    ${PORTAUDIO_INCLUDE}
    ${WEBRTC_AP_INCLUDE_DIRS}
    ${GSTREAMER_INCLUDE_DIRS}
)

target_link_libraries(med_agent_cpp_core
  PUBLIC
    ${PORTAUDIO_LIB}
    ${WEBRTC_AUDIO_LIB}
    ${VOSK_LIB}
    ${GSTREAMER_LIBRARIES}
    asound
)

target_compile_options(med_agent_cpp_core PRIVATE -Wall -Wextra -O2 ${GSTREAMER_CFLAGS_OTHER} ${WEBRTC_AP_CFLAGS_OTHER})

# ---- pybind11 module (includes loan_bridge.cpp directly) ----
pybind11_add_module(med_agent_cpp_pybind MODULE
  src/bridge/pybind_module.cpp
  src/loan_bridge/loan_bridge.cpp
)

target_link_libraries(med_agent_cpp_pybind PRIVATE med_agent_cpp_core)
target_compile_definitions(med_agent_cpp_pybind PRIVATE VERSION_INFO="0.1.0")

# ---- Install ----
install(TARGETS med_agent_cpp_core
  ARCHIVE DESTINATION lib
  LIBRARY DESTINATION lib
  RUNTIME DESTINATION bin
)

set(PYTHON_INSTALL_DIR
    "lib/python${Python3_VERSION_MAJOR}.${Python3_VERSION_MINOR}/site-packages/${PROJECT_NAME}"
)

install(TARGETS med_agent_cpp_pybind
  LIBRARY DESTINATION ${PYTHON_INSTALL_DIR}
)

install(DIRECTORY bridge_python/
  DESTINATION ${PYTHON_INSTALL_DIR}
)

install(DIRECTORY include/
  DESTINATION include/${PROJECT_NAME}
)

ament_export_dependencies(rclcpp std_msgs interfaces)

# ---- Pure C++ ASR node (replaces Python asr_node.py) ----
add_executable(asr_cpp_node src/nodes/asr_node.cpp)
target_link_libraries(asr_cpp_node med_agent_cpp_core rclcpp::rclcpp std_msgs::std_msgs__rosidl_typesupport_cpp jsoncpp_lib)
target_include_directories(asr_cpp_node PRIVATE ${PORTAUDIO_INCLUDE})

install(TARGETS asr_cpp_node
  DESTINATION lib/${PROJECT_NAME}
)

# ---- C++ Agent node: conversation, local llama-server HTTP, lexical RAG, reminders ----
add_executable(agent_cpp_node src/nodes/agent_node.cpp src/continuity/patent_runtime.cpp)
ament_target_dependencies(agent_cpp_node rclcpp std_msgs ament_index_cpp)
target_include_directories(agent_cpp_node PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_link_libraries(agent_cpp_node jsoncpp_lib CURL::libcurl OpenSSL::Crypto)
install(TARGETS agent_cpp_node DESTINATION lib/${PROJECT_NAME})

add_executable(continuity_probe src/continuity/patent_probe.cpp src/continuity/patent_runtime.cpp)
target_include_directories(continuity_probe PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_link_libraries(continuity_probe jsoncpp_lib OpenSSL::Crypto)
install(TARGETS continuity_probe DESTINATION lib/${PROJECT_NAME})

add_executable(health_runtime_cpp_node src/nodes/health_runtime_node.cpp src/continuity/patent_runtime.cpp)
ament_target_dependencies(health_runtime_cpp_node rclcpp std_msgs)
target_include_directories(health_runtime_cpp_node PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_link_libraries(health_runtime_cpp_node jsoncpp_lib OpenSSL::Crypto)
install(TARGETS health_runtime_cpp_node DESTINATION lib/${PROJECT_NAME})

add_executable(health_analysis_cpp_node src/nodes/health_analysis_node.cpp)
ament_target_dependencies(health_analysis_cpp_node rclcpp std_msgs interfaces)
target_link_libraries(health_analysis_cpp_node jsoncpp_lib)
install(TARGETS health_analysis_cpp_node DESTINATION lib/${PROJECT_NAME})

add_executable(rag_manager_cpp_node src/nodes/rag_manager_node.cpp)
ament_target_dependencies(rag_manager_cpp_node rclcpp std_msgs interfaces)
target_link_libraries(rag_manager_cpp_node jsoncpp_lib SQLite::SQLite3)
install(TARGETS rag_manager_cpp_node DESTINATION lib/${PROJECT_NAME})

add_executable(tts_cpp_node src/nodes/tts_node.cpp)
ament_target_dependencies(tts_cpp_node rclcpp std_msgs)
target_link_libraries(tts_cpp_node jsoncpp_lib)
install(TARGETS tts_cpp_node DESTINATION lib/${PROJECT_NAME})

add_executable(reminder_cpp_node src/nodes/reminder_node.cpp)
ament_target_dependencies(reminder_cpp_node rclcpp std_msgs std_srvs interfaces)
target_link_libraries(reminder_cpp_node jsoncpp_lib SQLite::SQLite3)
install(TARGETS reminder_cpp_node DESTINATION lib/${PROJECT_NAME})

add_executable(vital_daemon_cpp_node src/nodes/vital_daemon_node.cpp)
ament_target_dependencies(vital_daemon_cpp_node rclcpp std_msgs interfaces)
target_link_libraries(vital_daemon_cpp_node jsoncpp_lib SQLite::SQLite3)
install(TARGETS vital_daemon_cpp_node DESTINATION lib/${PROJECT_NAME})

add_executable(image_capture_cpp_node src/nodes/image_capture_node.cpp)
ament_target_dependencies(image_capture_cpp_node rclcpp std_msgs)
target_include_directories(image_capture_cpp_node PRIVATE ${OpenCV_INCLUDE_DIRS})
target_link_libraries(image_capture_cpp_node jsoncpp_lib ${OpenCV_LIBS})
install(TARGETS image_capture_cpp_node DESTINATION lib/${PROJECT_NAME})

add_executable(vision_bridge_cpp_node src/nodes/vision_bridge_node.cpp)
ament_target_dependencies(vision_bridge_cpp_node rclcpp std_msgs)
target_link_libraries(vision_bridge_cpp_node jsoncpp_lib CURL::libcurl)
install(TARGETS vision_bridge_cpp_node DESTINATION lib/${PROJECT_NAME})

add_executable(web_ui_cpp_node src/nodes/web_ui_node.cpp)
ament_target_dependencies(web_ui_cpp_node rclcpp std_msgs)
target_link_libraries(web_ui_cpp_node jsoncpp_lib)
install(TARGETS web_ui_cpp_node DESTINATION lib/${PROJECT_NAME})

add_executable(ota_client_cpp_node src/nodes/ota_client_node.cpp)
ament_target_dependencies(ota_client_cpp_node rclcpp std_msgs interfaces)
target_link_libraries(ota_client_cpp_node jsoncpp_lib CURL::libcurl OpenSSL::SSL OpenSSL::Crypto)
install(TARGETS ota_client_cpp_node DESTINATION lib/${PROJECT_NAME})

# ---- Qt5 Dashboard UI (可选: BUILD_DASHBOARD=OFF 时跳过) ----
if(BUILD_DASHBOARD)
  add_executable(med_agent_dashboard
    src/ui/main.cpp
    src/ui/med_agent_dashboard.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/include/med_agent_cpp/ui/med_agent_dashboard.h
  )
  target_link_libraries(med_agent_dashboard
    med_agent_cpp_core
    rclcpp::rclcpp
    Qt5::Widgets Qt5::Core Qt5::Gui
    jsoncpp_lib
    ${STD_MSGS_TYPESUPPORT_LIB}
    ${ROSIDL_TYPESUPPORT_LIB}
    ${ROSIDL_RUNTIME_C_LIB}
  )
  target_include_directories(med_agent_dashboard PRIVATE
    ${PORTAUDIO_INCLUDE}
    ${ROS2_INCLUDE_DIR}
    ${STD_MSGS_INCLUDE_DIR}
  )
  install(TARGETS med_agent_dashboard
    DESTINATION lib/${PROJECT_NAME}
  )
endif()

# ---- Camera node (NvBufSurface zero-copy → ROS2, 需 JetPack; BUILD_NV_CAMERA=OFF 跳过) ----
if(BUILD_NV_CAMERA)
  add_executable(nv_camera_node
    src/camera/nv_camera_main.cpp
    src/camera/nv_camera.cpp
  )
  target_link_libraries(nv_camera_node
    med_agent_cpp_core
    rclcpp::rclcpp
    ${STD_MSGS_TYPESUPPORT_LIB}
    ${ROSIDL_TYPESUPPORT_LIB}
    ${ROSIDL_RUNTIME_C_LIB}
  )
  target_include_directories(nv_camera_node PRIVATE
    ${PORTAUDIO_INCLUDE}
    ${GSTREAMER_INCLUDE_DIRS}
    ${ROS2_INCLUDE_DIR}
    ${STD_MSGS_INCLUDE_DIR}
  )
  install(TARGETS nv_camera_node
    DESTINATION lib/${PROJECT_NAME}
  )
endif()

ament_package()
