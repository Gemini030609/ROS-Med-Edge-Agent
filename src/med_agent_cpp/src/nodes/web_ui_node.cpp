#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <jsoncpp/json/json.h>

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <csignal>
#include <cstring>
#include <deque>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

using String = std_msgs::msg::String;

namespace {

std::string write_json(const Json::Value& v) {
    Json::StreamWriterBuilder b;
    b["emitUTF8"] = true;
    b["indentation"] = "";
    return Json::writeString(b, v);
}

constexpr const char* kConsoleHtml = R"HTML(<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>端云协同医疗语音智能体 · 控制端</title>
<style>
  :root { --bg:#0b1220; --panel:#121b2e; --border:#1f2e4d; --text:#e6edf7; --muted:#8fa3c4; --accent:#38bdf8; --ok:#22c55e; --warn:#f59e0b; --danger:#ef4444; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif; background:var(--bg); color:var(--text); display:flex; flex-direction:column; height:100vh; }
  header { display:flex; align-items:center; justify-content:space-between; padding:12px 20px; background:var(--panel); border-bottom:1px solid var(--border); gap:12px; flex-wrap:wrap; }
  header h1 { margin:0; font-size:16px; font-weight:600; display:flex; align-items:center; gap:8px; }
  .badges { display:flex; gap:8px; flex-wrap:wrap; font-size:12px; }
  .badge { padding:3px 10px; border-radius:999px; background:#1b2944; border:1px solid var(--border); color:var(--muted); }
  .badge.ok { color:#86efac; border-color:#166534; }
  .badge.cloud { color:#7dd3fc; border-color:#0369a1; }
  .badge.warn { color:#fde68a; border-color:#92400e; }
  main { flex:1; display:grid; grid-template-columns:1.6fr 1fr; gap:14px; padding:14px; min-height:0; }
  @media (max-width:960px) { main { grid-template-columns:1fr; overflow:auto; } }
  .card { background:var(--panel); border:1px solid var(--border); border-radius:12px; display:flex; flex-direction:column; min-height:0; overflow:hidden; }
  .card-hd { padding:10px 14px; border-bottom:1px solid var(--border); font-size:13px; font-weight:600; color:var(--muted); display:flex; justify-content:space-between; align-items:center; }
  .chat-log { flex:1; overflow-y:auto; padding:14px; display:flex; flex-direction:column; gap:10px; }
  .msg { max-width:86%; padding:10px 14px; border-radius:12px; line-height:1.55; font-size:14px; white-space:pre-wrap; word-break:break-word; }
  .msg.user { align-self:flex-end; background:#1d4ed8; color:#fff; border-bottom-right-radius:4px; }
  .msg.bot { align-self:flex-start; background:#17233b; border:1px solid var(--border); border-bottom-left-radius:4px; }
  .msg .meta { font-size:11px; color:var(--muted); margin-top:6px; display:flex; gap:10px; flex-wrap:wrap; }
  .quick { display:flex; gap:6px; padding:8px 12px; border-top:1px solid var(--border); flex-wrap:wrap; }
  .chip { background:#18243d; border:1px solid var(--border); color:var(--text); padding:5px 10px; border-radius:999px; font-size:12px; cursor:pointer; }
  .chip:hover { border-color:var(--accent); color:var(--accent); }
  .composer { display:flex; gap:8px; padding:10px 12px; border-top:1px solid var(--border); }
  .composer input { flex:1; background:#0d1526; border:1px solid var(--border); color:var(--text); padding:10px 12px; border-radius:8px; font-size:14px; outline:none; }
  .composer input:focus { border-color:var(--accent); }
  .btn { background:#0284c7; border:none; color:#fff; padding:8px 14px; border-radius:8px; cursor:pointer; font-size:13px; font-weight:500; }
  .btn.sec { background:#1f2e4d; color:var(--text); }
  .btn.danger { background:#b91c1c; }
  .side { display:flex; flex-direction:column; gap:12px; min-height:0; overflow-y:auto; }
  .kv { padding:10px 14px; font-size:12px; line-height:1.6; }
  .kv pre { margin:0; white-space:pre-wrap; word-break:break-word; font-family:ui-monospace,Consolas,monospace; font-size:11.5px; color:#cbd5e1; max-height:170px; overflow:auto; }
  a.link { color:var(--accent); text-decoration:none; font-size:12px; }
</style>
</head>
<body>
<header>
  <h1>🩺 端云协同医疗语音智能体 <a class="link" href="/kiosk" target="_blank">打开大屏卡片端 ↗</a></h1>
  <div class="badges">
    <span id="b-phase" class="badge">状态: --</span>
    <span id="b-route" class="badge">路由: --</span>
    <span id="b-privacy" class="badge">隐私: --</span>
    <span id="b-ttft" class="badge ok">首字: --</span>
    <span id="b-total" class="badge">总耗时: --</span>
    <span id="b-power" class="badge">功耗: active</span>
    <button class="btn danger" onclick="post('/api/speech/stop',{})">停止播报</button>
    <button class="btn sec" onclick="post('/api/power/wake',{reason:'web_ui'})">唤醒端侧</button>
  </div>
</header>
<main>
  <section class="card">
    <div class="card-hd"><span>实时流式对话（SSE）</span><span id="sse-state">连接中...</span></div>
    <div id="chat" class="chat-log"></div>
    <div class="quick">
      <button class="chip" onclick="sendText('提醒我晚上八点吃降压药')">用药提醒(快环)</button>
      <button class="chip" onclick="sendText('记录血压140/90')">记录血压(快环)</button>
      <button class="chip" onclick="sendText('请详细解释为什么血压140/90需要低盐饮食和规律监测')">复杂咨询(端云路由)</button>
      <button class="chip" onclick="sendText('提醒我晚上八点吃布洛芬600mg一天三次，我在吃阿司匹林而且有胃溃疡')">安全护盾拦截测试</button>
      <button class="chip" onclick="sendText('帮我看看皮肤红疹')">皮肤检查(媒体留端)</button>
      <button class="chip" onclick="sendText('设备自检')">设备自检</button>
    </div>
    <div class="composer">
      <input id="inp" placeholder="输入医疗健康问题或语音指令，按回车发送..." onkeydown="if(event.key==='Enter')sendInput()">
      <button class="btn" onclick="sendInput()">发送</button>
    </div>
  </section>
  <aside class="side">
    <div class="card"><div class="card-hd"><span>关联显示卡片 / 提醒</span></div><div class="kv"><pre id="p-card">暂无</pre></div></div>
    <div class="card"><div class="card-hd"><span>主动预警 / 健康事件</span></div><div class="kv"><pre id="p-alert">暂无</pre></div></div>
    <div class="card"><div class="card-hd"><span>RAG 知识来源</span></div><div class="kv"><pre id="p-rag">暂无</pre></div></div>
    <div class="card"><div class="card-hd"><span>状态连续性追踪（WAL / 向量钟 / 租约）</span></div><div class="kv"><pre id="p-trace">暂无</pre></div></div>
  </aside>
</main>
<script>
const chat = document.getElementById('chat');
const turns = new Map();
function addMsg(role, text, meta) {
  const el = document.createElement('div');
  el.className = 'msg ' + role;
  el.textContent = text;
  if (meta) { const m = document.createElement('div'); m.className = 'meta'; m.textContent = meta; el.appendChild(m); }
  chat.appendChild(el);
  chat.scrollTop = chat.scrollHeight;
  return el;
}
function upsertStream(ev) {
  let el = turns.get(ev.turn_id);
  if (!el) { el = addMsg('bot', ''); turns.set(ev.turn_id, el); }
  el.textContent = ev.partial || '';
  const parts = [];
  if (ev.target) parts.push('执行端: ' + ev.target);
  if (ev.ttft_ms) parts.push('首字: ' + ev.ttft_ms + 'ms');
  if (ev.first_sentence_ms) parts.push('首句: ' + ev.first_sentence_ms + 'ms');
  if (ev.done && ev.total_ms) parts.push('总计: ' + ev.total_ms + 'ms');
  if (parts.length) { const m = document.createElement('div'); m.className = 'meta'; m.textContent = parts.join(' · '); el.appendChild(m); }
  if (ev.ttft_ms) document.getElementById('b-ttft').textContent = '首字: ' + ev.ttft_ms + 'ms';
  if (ev.done && ev.total_ms) document.getElementById('b-total').textContent = '总耗时: ' + ev.total_ms + 'ms';
  chat.scrollTop = chat.scrollHeight;
}
async function post(url, body) {
  await fetch(url, { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
}
async function sendText(t) {
  if (!t.trim()) return;
  addMsg('user', t);
  await post('/api/send', { text: t });
}
function sendInput() {
  const inp = document.getElementById('inp');
  const v = inp.value.trim();
  if (!v) return;
  inp.value = '';
  sendText(v);
}
function pretty(s) {
  try { return JSON.stringify(JSON.parse(s), null, 2); } catch { return s || '暂无'; }
}
function applyState(s) {
  if (s.status) { try { const st = JSON.parse(s.status); document.getElementById('b-phase').textContent = '状态: ' + (st.phase || '--'); } catch {} }
  if (s.route) { try { const r = JSON.parse(s.route); const el = document.getElementById('b-route'); el.textContent = '路由: ' + (r.target || '--'); el.className = 'badge ' + (r.target === 'cloud' ? 'cloud' : 'ok'); document.getElementById('b-privacy').textContent = '隐私: ' + (r.privacy || '--'); if (r.ttft_ms) document.getElementById('b-ttft').textContent = '首字: ' + r.ttft_ms + 'ms'; if (r.total_ms) document.getElementById('b-total').textContent = '总耗时: ' + r.total_ms + 'ms'; } catch {} }
  if (s.power_state) { try { const p = JSON.parse(s.power_state); document.getElementById('b-power').textContent = '功耗: ' + (p.phase || 'active'); } catch {} }
  if (s.display_card) document.getElementById('p-card').textContent = pretty(s.display_card);
  if (s.proactive_alert) document.getElementById('p-alert').textContent = pretty(s.proactive_alert);
  if (s.rag_sources) document.getElementById('p-rag').textContent = pretty(s.rag_sources);
  if (s.continuity_trace) document.getElementById('p-trace').textContent = pretty(s.continuity_trace);
}
fetch('/api/edge_state').then(r => r.json()).then(applyState);
const es = new EventSource('/api/stream');
es.onopen = () => document.getElementById('sse-state').textContent = '已连接 · 实时推送';
es.onerror = () => document.getElementById('sse-state').textContent = '重连中...';
es.addEventListener('stream', e => { try { upsertStream(JSON.parse(e.data)); } catch {} });
es.addEventListener('text_response', e => {
  const txt = e.data;
  const last = chat.lastElementChild;
  if (!last || !last.classList.contains('bot') || !last.textContent.startsWith(txt.slice(0, 12))) addMsg('bot', txt);
});
es.addEventListener('route', e => applyState({ route: e.data }));
es.addEventListener('status', e => applyState({ status: e.data }));
es.addEventListener('display_card', e => applyState({ display_card: e.data }));
es.addEventListener('reminder_card', e => applyState({ display_card: e.data }));
es.addEventListener('proactive_alert', e => applyState({ proactive_alert: e.data }));
es.addEventListener('rag_sources', e => applyState({ rag_sources: e.data }));
es.addEventListener('continuity_trace', e => applyState({ continuity_trace: e.data }));
es.addEventListener('power_state', e => applyState({ power_state: e.data }));
</script>
</body>
</html>)HTML";

constexpr const char* kKioskHtml = R"HTML(<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>关联显示设备 · 医疗卡片大屏</title>
<style>
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif; background:#07101f; color:#f1f5f9; display:flex; flex-direction:column; min-height:100vh; padding:28px; }
  .top { display:flex; justify-content:space-between; align-items:center; margin-bottom:24px; color:#94a3b8; font-size:15px; }
  .card { flex:1; background:#111c33; border:1px solid #1e3357; border-radius:20px; padding:32px; display:flex; flex-direction:column; justify-content:center; gap:18px; }
  .title { font-size:28px; font-weight:700; color:#38bdf8; }
  .body { font-size:24px; line-height:1.7; white-space:pre-wrap; }
  .warn { display:inline-block; background:#78350f; color:#fde68a; padding:6px 14px; border-radius:999px; font-size:15px; width:fit-content; }
  .foot { font-size:14px; color:#94a3b8; margin-top:8px; }
</style>
</head>
<body>
<div class="top"><span id="dev">设备注册中...</span><span id="clock"></span></div>
<div class="card">
  <div id="title" class="title">等待健康交互卡片</div>
  <div id="warn" class="warn" style="display:none">低置信度提示：内容仅供参考，不能替代就医</div>
  <div id="body" class="body">请对着端侧语音设备说话，或在控制端输入问题。</div>
  <div id="foot" class="foot"></div>
</div>
<script>
const params = new URLSearchParams(location.search);
const scene = params.get('scene') || 'home_care';
const devId = params.get('id') || ('kiosk-' + scene);
async function reg() {
  await fetch('/api/device/register', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id:devId, type:'kiosk_display', scene, capabilities:['display']}) });
  document.getElementById('dev').textContent = '已绑定显示设备: ' + devId + ' · 场景: ' + scene;
}
reg();
setInterval(() => fetch('/api/device/heartbeat', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id:devId}) }), 10000);
setInterval(() => document.getElementById('clock').textContent = new Date().toLocaleTimeString(), 1000);
function showCard(raw) {
  try {
    const c = JSON.parse(raw);
    document.getElementById('title').textContent = c.title || c.kind || '健康卡片';
    document.getElementById('body').textContent = c.display || c.description || c.speech || raw;
    document.getElementById('warn').style.display = c.low_confidence ? 'inline-block' : 'none';
    document.getElementById('foot').textContent = c.sources ? ('来源: ' + c.sources.join(', ')) : (c.time ? ('提醒时间: ' + c.time) : '');
  } catch {}
}
const es = new EventSource('/api/stream');
es.addEventListener('display_card', e => showCard(e.data));
es.addEventListener('reminder_card', e => showCard(e.data));
es.addEventListener('stream', e => { try { const ev = JSON.parse(e.data); document.getElementById('title').textContent = '实时回答 (' + (ev.target || 'local') + ')'; document.getElementById('body').textContent = ev.partial || ''; } catch {} });
</script>
</body>
</html>)HTML";

}  // namespace

class WebUiCppNode final : public rclcpp::Node {
public:
    WebUiCppNode() : Node("web_ui_node") {
        declare_parameter("web_ui_host", "127.0.0.1");
        declare_parameter("web_ui_port", 8080);
        declare_parameter("web_ui_password", "");
        declare_parameter("web_ui_ip_whitelist", std::vector<std::string>{});
        declare_parameter("camera_device", 0);
        declare_parameter("camera_width", 640);
        declare_parameter("camera_height", 480);
        declare_parameter("web_control_enabled", true);
        declare_parameter("web_control_ttl_sec", 30.0);
        declare_parameter("camera_enabled", true);
        declare_parameter("private_scene", "home");

        host_ = get_parameter("web_ui_host").as_string();
        port_ = static_cast<int>(get_parameter("web_ui_port").as_int());

        auto sub = [this](const std::string& topic, std::string* slot, const std::string& sse_ev,
                          const rclcpp::QoS& qos = rclcpp::QoS(10)) {
            return create_subscription<String>(topic, qos, [this, slot, sse_ev](String::ConstSharedPtr m) {
                {
                    std::lock_guard<std::mutex> g(mutex_);
                    if (slot) *slot = m->data;
                }
                broadcast_sse(sse_ev, m->data);
            });
        };

        const auto tl_qos = rclcpp::QoS(1).reliable().transient_local();
        text_sub_ = sub("/text_response", &last_text_, "text_response");
        stream_sub_ = sub("/text_stream", &last_stream_, "stream", rclcpp::QoS(50));
        asr_sub_ = sub("/asr_result", &last_asr_, "asr");
        status_sub_ = sub("/edge_agent_status", &status_, "status", tl_qos);
        route_sub_ = sub("/edge_route_decision", &route_, "route");
        source_sub_ = sub("/rag_sources", &sources_, "rag_sources");
        capture_sub_ = sub("/capture_result", &capture_, "capture_result");
        hitl_sub_ = sub("/hitl_approval_request", &hitl_, "hitl", tl_qos);
        display_sub_ = sub("/display_card", &display_card_, "display_card");
        reminder_sub_ = sub("/reminder_card", &reminder_card_, "reminder_card");
        trace_sub_ = sub("/continuity_trace", &continuity_trace_, "continuity_trace", tl_qos);
        power_sub_ = sub("/power_state", &power_state_, "power_state", tl_qos);
        alert_sub_ = sub("/proactive_health_alert", &proactive_alert_, "proactive_alert");
        timeline_sub_ = sub("/health_event_timeline", &timeline_, "timeline");

        asr_pub_ = create_publisher<String>("/asr_result", 10);
        capture_pub_ = create_publisher<String>("/capture_request", 10);
        tts_ctl_pub_ = create_publisher<String>("/tts_control", 10);
        mic_pub_ = create_publisher<String>("/microphone_control", 10);
        hitl_pub_ = create_publisher<String>("/hitl_approval", 10);
        volume_pub_ = create_publisher<String>("/tts_volume_control", 10);
        device_reg_pub_ = create_publisher<String>("/device_register", 10);
        device_hb_pub_ = create_publisher<String>("/device_heartbeat", 10);
        power_wake_pub_ = create_publisher<String>("/power_wake", 10);

        server_thread_ = std::thread([this] { serve(); });
        RCLCPP_INFO(get_logger(), "C++ web UI (SSE + Kiosk) listening on %s:%d", host_.c_str(), port_);
    }

    ~WebUiCppNode() override {
        running_.store(false);
        sse_cv_.notify_all();
        if (server_fd_ >= 0) {
            shutdown(server_fd_, SHUT_RDWR);
            close(server_fd_);
            server_fd_ = -1;
        }
        if (server_thread_.joinable()) server_thread_.join();
    }

private:
    struct SseEvent {
        uint64_t seq = 0;
        std::string event;
        std::string data;
    };

    void broadcast_sse(const std::string& event, const std::string& data) {
        std::lock_guard<std::mutex> lk(sse_mutex_);
        sse_events_.push_back({++sse_seq_, event, data});
        if (sse_events_.size() > 256) sse_events_.pop_front();
        sse_cv_.notify_all();
    }

    std::string json_state() {
        std::lock_guard<std::mutex> g(mutex_);
        Json::Value v;
        v["text_response"] = last_text_;
        v["asr_result"] = last_asr_;
        v["status"] = status_;
        v["route"] = route_;
        v["rag_sources"] = sources_;
        v["capture_result"] = capture_;
        v["hitl_pending"] = hitl_;
        v["display_card"] = display_card_;
        v["reminder_card"] = reminder_card_;
        v["continuity_trace"] = continuity_trace_;
        v["power_state"] = power_state_;
        v["proactive_alert"] = proactive_alert_;
        v["timeline"] = timeline_;
        return write_json(v);
    }

    static std::string body_of(const std::string& req) {
        auto p = req.find("\r\n\r\n");
        return p == std::string::npos ? "" : req.substr(p + 4);
    }

    static bool send_all(int fd, const std::string& s) {
        size_t sent = 0;
        while (sent < s.size()) {
            ssize_t n = send(fd, s.data() + sent, s.size() - sent, MSG_NOSIGNAL);
            if (n <= 0) return false;
            sent += static_cast<size_t>(n);
        }
        return true;
    }

    void reply(int fd, int code, const std::string& type, const std::string& data) {
        std::string status = code == 200 ? "OK" : (code == 404 ? "Not Found" : "Bad Request");
        std::ostringstream h;
        h << "HTTP/1.1 " << code << " " << status
          << "\r\nContent-Type: " << type
          << "\r\nAccess-Control-Allow-Origin: *"
          << "\r\nAccess-Control-Allow-Headers: Content-Type"
          << "\r\nContent-Length: " << data.size()
          << "\r\nConnection: close\r\n\r\n" << data;
        send_all(fd, h.str());
    }

    void serve_sse(int fd) {
        const std::string hdr =
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: text/event-stream; charset=utf-8\r\n"
            "Cache-Control: no-cache\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Connection: keep-alive\r\n\r\n";
        if (!send_all(fd, hdr)) return;
        uint64_t cursor = 0;
        {
            std::lock_guard<std::mutex> lk(sse_mutex_);
            cursor = sse_seq_;
        }
        while (running_.load()) {
            std::vector<SseEvent> batch;
            {
                std::unique_lock<std::mutex> lk(sse_mutex_);
                sse_cv_.wait_for(lk, std::chrono::seconds(15),
                    [&] { return !running_.load() || sse_seq_ > cursor; });
                if (!running_.load()) break;
                for (const auto& ev : sse_events_) {
                    if (ev.seq > cursor) batch.push_back(ev);
                }
                if (!batch.empty()) cursor = batch.back().seq;
            }
            if (batch.empty()) {
                if (!send_all(fd, ": ping\n\n")) break;
                continue;
            }
            for (const auto& ev : batch) {
                std::ostringstream frame;
                frame << "event: " << ev.event << "\n";
                std::istringstream lines(ev.data);
                std::string line;
                while (std::getline(lines, line)) {
                    if (!line.empty() && line.back() == '\r') line.pop_back();
                    frame << "data: " << line << "\n";
                }
                frame << "\n";
                if (!send_all(fd, frame.str())) return;
            }
        }
    }

    static bool read_http_request(int fd, std::string& req) {
        req.clear();
        constexpr size_t kMaxReqBytes = 65536;
        char buf[4096];
        size_t header_end = std::string::npos;
        size_t content_length = 0;
        while (req.size() < kMaxReqBytes) {
            const ssize_t n = recv(fd, buf, sizeof(buf), 0);
            if (n <= 0) break;
            req.append(buf, static_cast<size_t>(n));
            if (header_end == std::string::npos) {
                header_end = req.find("\r\n\r\n");
                if (header_end != std::string::npos) {
                    const std::string hdrs = req.substr(0, header_end);
                    std::istringstream hs(hdrs);
                    std::string hline;
                    while (std::getline(hs, hline)) {
                        std::string lower = hline;
                        for (char& ch : lower) ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
                        if (lower.rfind("content-length:", 0) == 0) {
                            try { content_length = std::stoull(hline.substr(15)); } catch (...) { content_length = 0; }
                            if (content_length > kMaxReqBytes) content_length = kMaxReqBytes;
                        }
                    }
                }
            }
            if (header_end != std::string::npos && req.size() >= header_end + 4 + content_length) {
                return true;
            }
        }
        return !req.empty();
    }

    void handle_client(int fd) {
        struct ClientGuard {
            std::atomic<int>& counter;
            int sock;
            ~ClientGuard() { close(sock); --counter; }
        } guard{active_clients_, fd};

        timeval tv{};
        tv.tv_sec = 5;
        tv.tv_usec = 0;
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

        std::string req;
        if (!read_http_request(fd, req)) return;
        std::istringstream line(req);
        std::string method, raw_path, ver;
        line >> method >> raw_path >> ver;
        std::string path = raw_path;
        const auto q = path.find('?');
        if (q != std::string::npos) path = path.substr(0, q);
        auto b = body_of(req);

        if (method == "OPTIONS") { reply(fd, 200, "text/plain", ""); return; }
        if (path == "/api/stream" && method == "GET") { serve_sse(fd); return; }
        if (path == "/api/edge_state" || path == "/api/telemetry" || path == "/api/history" || path == "/api/analysis") {
            reply(fd, 200, "application/json", json_state()); return;
        }
        if (path == "/api/send" && method == "POST") {
            Json::Value v; Json::CharReaderBuilder rb; std::string e; std::istringstream in(b);
            if (!Json::parseFromStream(rb, in, &v, &e)) {
                reply(fd, 400, "application/json", "{\"error\":\"invalid json\"}"); return;
            }
            asr_pub_->publish(String().set__data(v.get("text", v.get("message", "")).asString()));
            reply(fd, 200, "application/json", "{\"ok\":true}"); return;
        }
        if (path == "/api/capture" && method == "POST") {
            capture_pub_->publish(String().set__data(b));
            reply(fd, 200, "application/json", "{\"ok\":true}"); return;
        }
        if (path == "/api/speech/stop" && method == "POST") {
            tts_ctl_pub_->publish(String().set__data("stop"));
            reply(fd, 200, "application/json", "{\"ok\":true}"); return;
        }
        if (path == "/api/microphone/mute" && method == "POST") {
            mic_pub_->publish(String().set__data(b.find("false") != std::string::npos ? "unmute" : "mute"));
            reply(fd, 200, "application/json", "{\"ok\":true}"); return;
        }
        if (path == "/api/tts/volume" && method == "POST") {
            volume_pub_->publish(String().set__data(b));
            reply(fd, 200, "application/json", "{\"ok\":true}"); return;
        }
        if (path == "/api/hitl/resolve" && method == "POST") {
            hitl_pub_->publish(String().set__data(b));
            reply(fd, 200, "application/json", "{\"ok\":true}"); return;
        }
        if (path == "/api/device/register" && method == "POST") {
            device_reg_pub_->publish(String().set__data(b));
            reply(fd, 200, "application/json", "{\"ok\":true}"); return;
        }
        if (path == "/api/device/heartbeat" && method == "POST") {
            device_hb_pub_->publish(String().set__data(b));
            reply(fd, 200, "application/json", "{\"ok\":true}"); return;
        }
        if (path == "/api/power/wake" && method == "POST") {
            power_wake_pub_->publish(String().set__data(b.empty() ? "web_ui" : b));
            reply(fd, 200, "application/json", "{\"ok\":true}"); return;
        }
        if (path == "/kiosk") {
            reply(fd, 200, "text/html; charset=utf-8", kKioskHtml); return;
        }
        if (path == "/" || path == "/index.html") {
            reply(fd, 200, "text/html; charset=utf-8", kConsoleHtml); return;
        }
        reply(fd, 404, "application/json", "{\"error\":\"not found\"}");
    }

    void serve() {
        server_fd_ = socket(AF_INET, SOCK_STREAM, 0);
        if (server_fd_ < 0) return;
        int one = 1;
        setsockopt(server_fd_, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
        sockaddr_in a{};
        a.sin_family = AF_INET;
        a.sin_port = htons(static_cast<uint16_t>(port_));
        a.sin_addr.s_addr = inet_addr(host_.c_str());
        if (bind(server_fd_, reinterpret_cast<sockaddr*>(&a), sizeof(a)) < 0 || listen(server_fd_, 16) < 0) return;
        while (running_.load()) {
            int fd = accept(server_fd_, nullptr, nullptr);
            if (fd < 0) {
                if (running_.load()) std::this_thread::sleep_for(std::chrono::milliseconds(10));
                continue;
            }
            if (active_clients_.load() >= 32) {
                reply(fd, 503, "application/json", "{\"error\":\"too many connections\"}");
                close(fd);
                continue;
            }
            ++active_clients_;
            std::thread(&WebUiCppNode::handle_client, this, fd).detach();
        }
    }

    std::string host_, last_text_, last_stream_, last_asr_, status_, route_, sources_, capture_, hitl_;
    std::string display_card_, reminder_card_, continuity_trace_, power_state_, proactive_alert_, timeline_;
    int port_ = 8080, server_fd_ = -1;
    std::atomic<bool> running_{true};
    std::atomic<int> active_clients_{0};
    std::thread server_thread_;
    std::mutex mutex_;
    std::mutex sse_mutex_;
    std::condition_variable sse_cv_;
    std::deque<SseEvent> sse_events_;
    uint64_t sse_seq_ = 0;

    rclcpp::Subscription<String>::SharedPtr text_sub_, stream_sub_, asr_sub_, status_sub_, route_sub_, source_sub_;
    rclcpp::Subscription<String>::SharedPtr capture_sub_, hitl_sub_, display_sub_, reminder_sub_, trace_sub_, power_sub_, alert_sub_, timeline_sub_;
    rclcpp::Publisher<String>::SharedPtr asr_pub_, capture_pub_, tts_ctl_pub_, mic_pub_, hitl_pub_, volume_pub_;
    rclcpp::Publisher<String>::SharedPtr device_reg_pub_, device_hb_pub_, power_wake_pub_;
};

int main(int argc, char** argv) {
    std::signal(SIGPIPE, SIG_IGN);
    rclcpp::init(argc, argv);
    auto n = std::make_shared<WebUiCppNode>();
    rclcpp::spin(n);
    rclcpp::shutdown();
    return 0;
}
