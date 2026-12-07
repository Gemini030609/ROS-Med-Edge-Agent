/// @file med_agent_dashboard.cpp — Qt5 仪表盘 + ROS2 桥接实现
///
/// ROS2 依赖完全隔离在此 .cpp 中 (PIMPL), 头文件不包含任何 ROS2 头文件.

#include "med_agent_cpp/ui/med_agent_dashboard.h"

#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>

#include <QApplication>
#include <QVBoxLayout>
#include <QHBoxLayout>
#include <QSplitter>
#include <QTextEdit>
#include <QLabel>
#include <QGroupBox>
#include <QStatusBar>
#include <QPushButton>
#include <QScrollArea>
#include <QPainter>
#include <QPen>
#include <QBrush>
#include <QFont>
#include <QPalette>
#include <QColor>
#include <QTextCursor>
#include <QDateTime>
#include <QMessageBox>
#include <QTimer>
#include <QFrame>

#include <sys/sysinfo.h>
#include <cstdio>
#include <fstream>
#include <sstream>
#include <jsoncpp/json/json.h>

namespace med_agent_cpp {

// ============================================================================
// 亮色主题配色
// ============================================================================

static const QColor kColorBg        = QColor(245, 247, 250); // light gray bg
static const QColor kColorPanel     = QColor(255, 255, 255); // white panel
static const QColor kColorText      = QColor(40, 44, 52); // dark text
static const QColor kColorAccent    = QColor(30, 136, 229); // medical blue
static const QColor kColorMuted     = QColor(120, 124, 132); // gray
static const QColor kColorSuccess   = QColor(46, 160, 67); // green
static const QColor kColorUser      = QColor(25, 118, 210); // blue
static const QColor kColorAssistant = QColor(46, 125, 50); // green
static const QColor kColorTTS       = QColor(230, 120, 30); // orange

// ============================================================================
// StatusIndicator
// ============================================================================

StatusIndicator::StatusIndicator(const QString& label, QWidget* parent)
    : QWidget(parent), label_(label) {
    setMinimumHeight(32);
    setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Fixed);
}

void StatusIndicator::setOnline(bool online) {
    if (online_ == online) return;
    online_ = online;
    update();
}

void StatusIndicator::setLabel(const QString& text) {
    label_ = text;
    update();
}

void StatusIndicator::paintEvent(QPaintEvent*) {
    QPainter p(this);
    p.setRenderHint(QPainter::Antialiasing);
    int dot_r = 6, dot_x = 8, dot_y = height() / 2;
    QColor dot_color = online_ ? kColorSuccess : kColorMuted;
    p.setBrush(dot_color);
    p.setPen(Qt::NoPen);
    p.drawEllipse(QPoint(dot_x + dot_r, dot_y), dot_r, dot_r);
    p.setPen(kColorText);
    p.setFont(QFont("Sans", 11));
    QRect text_rect(dot_x + 24, 0, width() - 32, height());
    p.drawText(text_rect, Qt::AlignVCenter | Qt::AlignLeft, label_);
}

// ============================================================================
// VitalsPanel
// ============================================================================

VitalsPanel::VitalsPanel(QWidget* parent) : QWidget(parent) {
    auto* layout = new QVBoxLayout(this);
    layout->setContentsMargins(8, 8, 8, 8);
    layout->setSpacing(6);

    auto* title = new QLabel(QString::fromUtf8("生命体征"));
    title->setFont(QFont("Sans", 13, QFont::Bold));
    title->setStyleSheet(QString("color: %1;").arg(kColorAccent.name()));
    layout->addWidget(title);

    auto make_row = [this, layout](const QString& name) {
        auto* row = new QHBoxLayout();
        auto* nlabel = new QLabel(name);
        nlabel->setFont(QFont("Sans", 11));
        nlabel->setStyleSheet(QString("color: %1;").arg(kColorMuted.name()));
        auto* vlabel = new QLabel(QString::fromUtf8("\xe2\x80\x94"));
        vlabel->setFont(QFont("Sans", 12, QFont::Bold));
        vlabel->setStyleSheet(QString("color: %1;").arg(kColorAccent.name()));
        row->addWidget(nlabel);
        row->addStretch();
        row->addWidget(vlabel);
        layout->addLayout(row);
        vitals_[name] = vlabel;
    };

    make_row(QString::fromUtf8("血糖"));
    make_row(QString::fromUtf8("收缩压"));
    make_row(QString::fromUtf8("舒张压"));
    make_row(QString::fromUtf8("心率"));
    make_row(QString::fromUtf8("体温"));
    make_row(QString::fromUtf8("血氧"));
    layout->addStretch();
}

void VitalsPanel::updateVital(const QString& name, const QString& value, const QString& unit) {
    if (!vitals_.contains(name)) return;
    vitals_[name]->setText(value + " " + unit);
}

// ============================================================================
// MedAgentDashboard
// ============================================================================

MedAgentDashboard::MedAgentDashboard(QWidget* parent) : QMainWindow(parent) {
    setWindowTitle(QString::fromUtf8("Med-Agent 个人健康智能体"));
    resize(1280, 800);
    setupUI();
    setupStyle();

    msg_timer_ = new QTimer(this);
    connect(msg_timer_, &QTimer::timeout, this, &MedAgentDashboard::processMessages);
    msg_timer_->start(50);

    sys_timer_ = new QTimer(this);
    connect(sys_timer_, &QTimer::timeout, this, &MedAgentDashboard::updateSystemInfo);
    sys_timer_->start(500);
}

MedAgentDashboard::~MedAgentDashboard() = default;

void MedAgentDashboard::setupStyle() {
    QPalette pal;
    pal.setColor(QPalette::Window, kColorBg);
    pal.setColor(QPalette::WindowText, kColorText);
    pal.setColor(QPalette::Base, kColorPanel);
    pal.setColor(QPalette::Text, kColorText);
    pal.setColor(QPalette::Button, QColor(225, 230, 236));
    pal.setColor(QPalette::ButtonText, kColorText);
    pal.setColor(QPalette::Highlight, kColorAccent);
    pal.setColor(QPalette::HighlightedText, QColor(255, 255, 255));
    setPalette(pal);

    setStyleSheet(QString(
        "QMainWindow { background-color: %1; }"
        "QGroupBox {"
        "  color: %2; font-weight: bold; font-size: 12px;"
        "  border: 1px solid %3; border-radius: 8px; margin-top: 12px; padding-top: 8px;"
        "}"
        "QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }"
        "QTextEdit { background-color: %4; color: %2; border: none; border-radius: 4px; }"
        "QPushButton { background-color: %5; color: %2; border: none; border-radius: 4px;"
        "  padding: 6px 16px; font-size: 11px; }"
        "QPushButton:hover { background-color: %6; }"
        "QStatusBar { background-color: %1; color: %2; border-top: 1px solid %3; }"
        "QScrollBar:vertical { background: %1; width: 8px; }"
        "QScrollBar::handle:vertical { background: %5; border-radius: 4px; }"
    ).arg(kColorBg.name(), kColorText.name(), kColorMuted.name(),
          QColor(238, 242, 248).name(), QColor(200, 208, 220).name(),
          QColor(180, 190, 205).name()));
}

void MedAgentDashboard::setupUI() {
    auto* central = new QWidget();
    auto* main_layout = new QHBoxLayout(central);
    main_layout->setContentsMargins(10, 10, 10, 10);
    main_layout->setSpacing(10);

    // ---- LEFT PANEL ----
    auto* left_panel = new QWidget();
    left_panel->setFixedWidth(280);
    auto* left_layout = new QVBoxLayout(left_panel);
    left_layout->setContentsMargins(0, 0, 0, 0);
    left_layout->setSpacing(10);

    // System status
    auto* status_group = new QGroupBox(QString::fromUtf8("系统状态"));
    auto* status_layout = new QVBoxLayout(status_group);
    asr_status_ = new StatusIndicator("ASR 语音识别");
    llm_status_ = new StatusIndicator("LLM 大模型");
    tts_status_ = new StatusIndicator("TTS 语音合成");
    cam_status_ = new StatusIndicator("Camera 摄像头");
    status_layout->addWidget(asr_status_);
    status_layout->addWidget(llm_status_);
    status_layout->addWidget(tts_status_);
    status_layout->addWidget(cam_status_);
    left_layout->addWidget(status_group);

    // Vitals
    auto* vital_group = new QGroupBox(QString::fromUtf8("生命体征"));
    vitals_panel_ = new VitalsPanel();
    auto* vital_layout = new QVBoxLayout(vital_group);
    vital_layout->addWidget(vitals_panel_);
    left_layout->addWidget(vital_group);

    // System info
    auto* stats_group = new QGroupBox(QString::fromUtf8("系统信息"));
    auto* stats_layout = new QVBoxLayout(stats_group);
    time_label_ = new QLabel(QString::fromUtf8("\xe2\x80\x94"));
    time_label_->setStyleSheet(QString("color: %1;").arg(kColorMuted.name()));
    mem_label_  = new QLabel(QString::fromUtf8("内存: —"));
    mem_label_->setStyleSheet(QString("color: %1;").arg(kColorMuted.name()));
    frame_label_= new QLabel(QString::fromUtf8("消息数: 0"));
    frame_label_->setStyleSheet(QString("color: %1;").arg(kColorMuted.name()));
    stats_layout->addWidget(time_label_);
    stats_layout->addWidget(mem_label_);
    stats_layout->addWidget(frame_label_);
    left_layout->addWidget(stats_group);

    auto* clear_btn = new QPushButton(QString::fromUtf8("清空对话"));
    connect(clear_btn, &QPushButton::clicked, this, &MedAgentDashboard::clearConversation);
    left_layout->addWidget(clear_btn);
    left_layout->addStretch();

    main_layout->addWidget(left_panel);

    // ---- RIGHT PANEL ----
    auto* right_panel = new QWidget();
    auto* right_layout = new QHBoxLayout(right_panel);
    right_layout->setContentsMargins(0, 0, 0, 0);

    auto* conv_group = new QGroupBox(QString::fromUtf8("对话记录"));
    auto* conv_layout = new QVBoxLayout(conv_group);
    conv_log_ = new QTextEdit();
    conv_log_->setReadOnly(true);
    conv_log_->setFont(QFont("Sans", 12));
    conv_log_->setPlaceholderText(QString::fromUtf8(
        "等待语音输入...\n\n试试说: \"你好你好，我的血压怎么样？\""));
    conv_log_->setStyleSheet(QString(
        "QTextEdit { background-color: %1; padding: 12px; }"
    ).arg(QColor(238, 242, 248).name()));
    conv_layout->addWidget(conv_log_);
    right_layout->addWidget(conv_group);

    main_layout->addWidget(right_panel, 1);
    setCentralWidget(central);

    // ---- StatusBar ----
    auto* sbar = statusBar();
    auto* sb_label = new QLabel(QString::fromUtf8(
        "🟢 系统就绪 | 说 \"你好你好\" 唤醒"));
    sb_label->setStyleSheet(QString("color: %1;").arg(kColorSuccess.name()));
    sbar->addWidget(sb_label);
    sbar->addPermanentWidget(new QLabel("ROS2 Humble | Jetson Orin | C++ Qt5"));
}

// ============================================================================
// Messages
// ============================================================================

void MedAgentDashboard::processMessages() {
    UIMessage msg;
    int processed = 0;
    while (msg_queue_.pop(msg) && processed < 20) {
        processed++;
        switch (msg.type) {
        case UIMessage::ASR_INPUT:
            appendConversation(QString::fromUtf8("👤 用户"), msg.text, kColorUser);
            break;
        case UIMessage::LLM_RESPONSE:
            appendConversation(QString::fromUtf8("🤖 助手"), msg.text, kColorAssistant);
            break;
        case UIMessage::TTS_TEXT:
            if (msg.text.size() < 30)
                appendConversation(QString::fromUtf8("🔊 播报"), msg.text, kColorTTS);
            break;
        case UIMessage::VISION_ANALYSIS: {
            QString desc = msg.fields.value("description", "");
            QString risk = msg.fields.value("risk", "low");
            QString body = msg.fields.value("body_part", "");
            if (!desc.isEmpty())
                appendConversation(QString::fromUtf8("🔬 皮肤分析"),
                    QString("[%1] %2\n%3").arg(body, risk, desc), kColorAccent);
            break;
        }
        default: break;
        }
        msg_count_++;
    }
    if (processed > 0)
        frame_label_->setText(QString::fromUtf8("消息数: %1").arg(msg_count_));
}

void MedAgentDashboard::appendConversation(
    const QString& role, const QString& text, const QColor& color) {
    QString ts = QDateTime::currentDateTime().toString("hh:mm:ss");
    QString display = text.size() > 800 ? text.left(800) + "..." : text;
    QString html = QString(
        "<div style='margin:6px 0;'>"
        "<span style='color:%1; font-weight:bold;'>[%2] %3</span><br>"
        "<span style='color:%4;'>%5</span>"
        "</div>"
    ).arg(color.name(), ts, role, kColorText.name(), display.toHtmlEscaped());
    conv_log_->moveCursor(QTextCursor::End);
    conv_log_->insertHtml(html);
    conv_log_->moveCursor(QTextCursor::End);
}

void MedAgentDashboard::setNodeStatus(const QString& node, bool online) {
    if (node == "asr")        asr_status_->setOnline(online);
    else if (node == "llm")   llm_status_->setOnline(online);
    else if (node == "tts")   tts_status_->setOnline(online);
    else if (node == "camera") cam_status_->setOnline(online);
}

void MedAgentDashboard::setVital(const QString& key, const QString& val) {
    QString value = val.section(' ', 0, 0);
    QString unit  = val.section(' ', 1, 1);
    static QMap<QString, QString> name_map = {
        {"glucose", QString::fromUtf8("血糖")},
        {"bp_sys", QString::fromUtf8("收缩压")},
        {"bp_dia", QString::fromUtf8("舒张压")},
        {"heart_rate", QString::fromUtf8("心率")},
        {"temperature", QString::fromUtf8("体温")},
        {"spo2", QString::fromUtf8("血氧")}
    };
    vitals_panel_->updateVital(name_map.value(key, key), value, unit);
}

void MedAgentDashboard::clearConversation() {
    conv_log_->clear();
    msg_count_ = 0;
    frame_label_->setText(QString::fromUtf8("消息数: 0"));
}

void MedAgentDashboard::updateSystemInfo() {
    time_label_->setText(QDateTime::currentDateTime().toString("yyyy-MM-dd hh:mm:ss"));
    struct sysinfo si;
    if (sysinfo(&si) == 0) {
        unsigned long used = (si.totalram - si.freeram) * si.mem_unit / 1024 / 1024;
        unsigned long total = si.totalram * si.mem_unit / 1024 / 1024;
        mem_label_->setText(QString::fromUtf8("内存: %1 / %2 MB").arg(used).arg(total));
    }
}

// ============================================================================
// MedAgentUIRosNode (PIMPL impl — ROS2 在这里)
// ============================================================================

struct MedAgentUIRosNode::Impl : public rclcpp::Node {
    MedAgentDashboard* dashboard;
    MessageQueue& mq;

    rclcpp::Subscription<std_msgs::msg::String>::SharedPtr asr_sub;
    rclcpp::Subscription<std_msgs::msg::String>::SharedPtr llm_sub;
    rclcpp::Subscription<std_msgs::msg::String>::SharedPtr tts_sub;
    rclcpp::Subscription<std_msgs::msg::String>::SharedPtr vision_sub;

    Impl(MedAgentDashboard* d)
        : Node("med_agent_ui"), dashboard(d), mq(d->messageQueue()) {

        asr_sub = create_subscription<std_msgs::msg::String>(
            "/asr_result", 10,
            [this](std_msgs::msg::String::SharedPtr m) { onASR(m); });
        llm_sub = create_subscription<std_msgs::msg::String>(
            "/text_response", 10,
            [this](std_msgs::msg::String::SharedPtr m) { onLLM(m); });
        tts_sub = create_subscription<std_msgs::msg::String>(
            "/tts_text_input", 10,
            [this](std_msgs::msg::String::SharedPtr m) { onTTS(m); });
        vision_sub = create_subscription<std_msgs::msg::String>(
            "/vision_analysis_result", 5,
            [this](std_msgs::msg::String::SharedPtr m) { onVision(m); });

        RCLCPP_INFO(get_logger(), "MedAgent UI bridge ready — 4 subscriptions");
    }

    void onASR(const std_msgs::msg::String::SharedPtr msg) {
        if (msg->data.empty()) return;
        UIMessage m; m.type = UIMessage::ASR_INPUT;
        m.text = QString::fromStdString(msg->data); mq.push(m);
        dashboard->setNodeStatus("asr", true);
    }
    void onLLM(const std_msgs::msg::String::SharedPtr msg) {
        if (msg->data.empty()) return;
        UIMessage m; m.type = UIMessage::LLM_RESPONSE;
        m.text = QString::fromStdString(msg->data); mq.push(m);
        dashboard->setNodeStatus("llm", true);
    }
    void onTTS(const std_msgs::msg::String::SharedPtr msg) {
        if (msg->data.empty()) return;
        UIMessage m; m.type = UIMessage::TTS_TEXT;
        m.text = QString::fromStdString(msg->data); mq.push(m);
        dashboard->setNodeStatus("tts", true);
    }
    void onVision(const std_msgs::msg::String::SharedPtr msg) {
        UIMessage m; m.type = UIMessage::VISION_ANALYSIS;
        try {
            Json::Value root; Json::CharReaderBuilder b;
            std::istringstream ss(msg->data); std::string errs;
            if (Json::parseFromStream(b, ss, &root, &errs)) {
                m.fields["description"] = QString::fromStdString(root.get("description","").asString());
                m.fields["risk"] = QString::fromStdString(root.get("risk_level","low").asString());
                m.fields["body_part"] = QString::fromStdString(root.get("body_part","").asString());
            }
        } catch (...) {}
        mq.push(m);
        dashboard->setNodeStatus("camera", true);
    }
};

MedAgentUIRosNode::MedAgentUIRosNode(MedAgentDashboard* dashboard)
    : impl_(std::make_shared<Impl>(dashboard)) {}
MedAgentUIRosNode::~MedAgentUIRosNode() = default;

std::shared_ptr<void> MedAgentUIRosNode::nodePtr() const {
    return impl_;
}

}  // namespace med_agent_cpp
