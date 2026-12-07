/// @file med_agent_dashboard.h
/// @brief C++ Qt5 医疗语音助手仪表盘 — 会话记录、生命体征、系统状态
///
/// 订阅的 ROS2 话题:
///   /asr_result          — 用户语音识别文本
///   /text_response       — LLM 回复文本
///   /tts_text_input      — TTS 播报文本
///   /vision_analysis_result — 皮肤/视觉分析结果
///
/// 架构:
///   Qt 主线程: UI 渲染 + 定时器驱动消息队列
///   ROS 线程:   rclcpp::spin 在后台线程分发 callback
///   MessageQueue: 线程安全队列桥接 ROS callback → Qt UI 更新
///
/// ╔════════════════════════════════════════════════════╗
/// ║  🤖 Med-Agent 健康智能体            ● 系统在线    ║
/// ╠════════════════════════════════════════════════════╣
/// ║ ┌──────────────┐ ┌──────────────────────────────┐ ║
/// ║ │  系统状态     │ │  对话记录                     │ ║
/// ║ │  ASR ● 在线  │ │                               │ ║
/// ║ │  LLM ● 在线  │ │  👤 用户: 你好你好高血压...    │ ║
/// ║ │  TTS ● 在线  │ │  🤖 助手: 高血压需要注意...    │ ║
/// ║ │  Cam ○ 离线  │ │  🔊 播报: 高血压需要注意...    │ ║
/// ║ │              │ │                               │ ║
/// ║ │  生命体征     │ │                               │ ║
/// ║ │  血糖: 5.6   │ │                               │ ║
/// ║ │  血压: 120/80│ │                               │ ║
/// ║ │  心率: 72    │ │                               │ ║
/// ║ └──────────────┘ └──────────────────────────────┘ ║
/// ╠════════════════════════════════════════════════════╣
/// ║ 状态栏: 最后一次交互 12:34:56 | 内存: 245MB       ║
/// ╚════════════════════════════════════════════════════╝

#pragma once

#include <QApplication>
#include <QMainWindow>
#include <QWidget>
#include <QVBoxLayout>
#include <QHBoxLayout>
#include <QSplitter>
#include <QTextEdit>
#include <QLabel>
#include <QGroupBox>
#include <QStatusBar>
#include <QTimer>
#include <QFrame>
#include <QPushButton>
#include <QScrollArea>
#include <QPainter>
#include <QFont>
#include <QPalette>
#include <QColor>
#include <QSizePolicy>
#include <QDateTime>
#include <QMutex>
#include <QQueue>
#include <QPair>
#include <QMap>

#include <atomic>
#include <memory>
#include <mutex>
#include <queue>
#include <string>
#include <thread>
#include <vector>
#include <functional>

namespace med_agent_cpp {

// ============================================================================
// Thread-safe message queue — 桥接 ROS callback 线程和 Qt 主线程
// ============================================================================

struct UIMessage {
    enum Type { ASR_INPUT, LLM_RESPONSE, TTS_TEXT, VISION_ANALYSIS, SYSTEM_STATUS };
    Type type;
    QString text;
    QMap<QString, QString> fields;  // for structured data (vitals, analysis)
    QDateTime timestamp;
};

class MessageQueue {
public:
    void push(UIMessage msg) {
        std::lock_guard lk(mutex_);
        queue_.push(std::move(msg));
    }
    bool pop(UIMessage& out) {
        std::lock_guard lk(mutex_);
        if (queue_.empty()) return false;
        out = std::move(queue_.front());
        queue_.pop();
        return true;
    }
    size_t size() const { std::lock_guard lk(mutex_); return queue_.size(); }

private:
    mutable std::mutex mutex_;
    std::queue<UIMessage> queue_;
};

// ============================================================================
// StatusIndicator — 带颜色圆点的状态指示器
// ============================================================================

class StatusIndicator : public QWidget {
    Q_OBJECT
public:
    explicit StatusIndicator(const QString& label, QWidget* parent = nullptr);
    void setOnline(bool online);
    void setLabel(const QString& text);
protected:
    void paintEvent(QPaintEvent* event) override;
private:
    QString label_;
    bool online_ = false;
};

// ============================================================================
// VitalsPanel — 生命体征显示面板
// ============================================================================

class VitalsPanel : public QWidget {
    Q_OBJECT
public:
    explicit VitalsPanel(QWidget* parent = nullptr);
    void updateVital(const QString& name, const QString& value, const QString& unit);
    void clear();
private:
    QVBoxLayout* layout_;
    QMap<QString, QLabel*> vitals_;
    QLabel* titleLabel();
};

// ============================================================================
// MedAgentDashboard — 主窗口
// ============================================================================

class MedAgentDashboard : public QMainWindow {
    Q_OBJECT
public:
    explicit MedAgentDashboard(QWidget* parent = nullptr);
    ~MedAgentDashboard();

    /// 获取消息队列引用 (给 ROS 节点推送消息)
    MessageQueue& messageQueue() { return msg_queue_; }

    /// 设置系统状态回调 (外部 ROS 节点调用)
    void setNodeStatus(const QString& node, bool online);
    void setVital(const QString& key, const QString& val);

public slots:
    void processMessages();    // 定时器回调: 从队列取消息更新 UI
    void clearConversation();
    void updateSystemInfo();

private:
    void setupUI();
    void setupStyle();

    // ---- 左侧面板 ----
    StatusIndicator* asr_status_;
    StatusIndicator* llm_status_;
    StatusIndicator* tts_status_;
    StatusIndicator* cam_status_;
    VitalsPanel* vitals_panel_;

    // ---- 中央面板 ----
    QTextEdit* conv_log_;
    QLabel* time_label_;
    QLabel* mem_label_;
    QLabel* frame_label_;

    // ---- 消息队列 + 定时器 ----
    MessageQueue msg_queue_;
    QTimer* msg_timer_;
    QTimer* sys_timer_;

    // ---- 统计 ----
    int msg_count_ = 0;
    int frame_count_ = 0;

    // ---- 辅助 ----
    void appendConversation(const QString& role, const QString& text, const QColor& color);
    QLabel* makeTitle(const QString& text);
};

// ============================================================================
// MedAgentUIRosNode — ROS2 桥接节点 (PIMPL 隐藏 ROS2 依赖)
// ============================================================================

class MedAgentUIRosNode {
public:
    explicit MedAgentUIRosNode(class MedAgentDashboard* dashboard);
    ~MedAgentUIRosNode();

    /// 获取底层 rclcpp::Node shared_ptr (用于添加到 executor)
    std::shared_ptr<void> nodePtr() const;

private:
    struct Impl;
    std::shared_ptr<Impl> impl_;
};

}  // namespace med_agent_cpp
