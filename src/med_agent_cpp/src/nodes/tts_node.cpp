#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <jsoncpp/json/json.h>

#include <atomic>
#include <condition_variable>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#ifndef _WIN32
#include <poll.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#endif

using String = std_msgs::msg::String;
namespace fs = std::filesystem;

namespace {

std::string shell_quote(const std::string& s) {
    std::string out = "'";
    for (char c : s) {
        if (c == '\'') out += "'\\''";
        else out += c;
    }
    return out + "'";
}

std::string compact_json(const Json::Value& v) {
    Json::StreamWriterBuilder wb;
    wb["indentation"] = "";
    wb["emitUTF8"] = true;
    return Json::writeString(wb, v);
}

bool is_valid_wav(const fs::path& p) {
    std::error_code ec;
    const auto sz = fs::file_size(p, ec);
    if (ec || sz <= 44) return false;
    std::ifstream in(p, std::ios::binary);
    if (!in) return false;
    char hdr[12]{};
    in.read(hdr, 12);
    if (in.gcount() < 12) return false;
    return std::string(hdr, 4) == "RIFF" && std::string(hdr + 8, 4) == "WAVE";
}

std::string find_piper_python(const std::string& piper_cmd) {
    if (!piper_cmd.empty() && fs::is_regular_file(piper_cmd)) {
        std::ifstream f(piper_cmd);
        std::string first_line;
        if (std::getline(f, first_line) && first_line.rfind("#!", 0) == 0) {
            std::string interp = first_line.substr(2);
            while (!interp.empty() && (interp.back() == '\r' || interp.back() == ' ')) interp.pop_back();
            const auto sp = interp.find(' ');
            if (sp != std::string::npos) interp = interp.substr(0, sp);
            if (interp.find("python") != std::string::npos && fs::is_regular_file(interp)) {
                return interp;
            }
        }
        auto sibling = fs::path(piper_cmd).parent_path() / "python";
        if (fs::is_regular_file(sibling)) return sibling.string();
    }
    if (const char* ws = std::getenv("MED_AGENT_WS")) {
        auto candidate = fs::path(ws) / "med-agent/bin/python";
        if (fs::is_regular_file(candidate)) return candidate.string();
    }
    return {};
}

constexpr const char* kPiperWorkerScript = R"PY(
import json, os, signal, subprocess, sys, time, wave
from piper.voice import PiperVoice

active_pacat = [None]
abort_flag = [False]

def on_abort(signum, frame):
    abort_flag[0] = True
    p = active_pacat[0]
    if p is not None and p.poll() is None:
        try:
            p.terminate()
        except Exception:
            pass

signal.signal(signal.SIGUSR1, on_abort)

model = sys.argv[1]
config = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else None
voice = PiperVoice.load(model, config_path=config) if config else PiperVoice.load(model)
rate = getattr(getattr(voice, "config", None), "sample_rate", 22050)
sys.stdout.write(json.dumps({"ready": True, "sample_rate": rate}) + "\n")
sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    abort_flag[0] = False
    try:
        req = json.loads(line)
        text = req.get("text", "")
        out = req.get("out", "")
        raw_play = bool(req.get("raw_play", False))
        device = req.get("device", "")
        t0 = time.perf_counter()
        if raw_play:
            cmd = ["pacat", "--raw", "--format=s16le", f"--rate={rate}", "--channels=1"]
            if device:
                cmd.append(f"--device={device}")
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
            active_pacat[0] = proc
            try:
                stream_fn = getattr(voice, "synthesize_stream_raw", None)
                if stream_fn is not None:
                    for chunk in stream_fn(text):
                        if abort_flag[0]:
                            break
                        if proc.stdin:
                            proc.stdin.write(chunk)
                else:
                    for chunk in voice.synthesize(text):
                        if abort_flag[0]:
                            break
                        data = getattr(chunk, "audio_int16_bytes", None)
                        if data and proc.stdin:
                            proc.stdin.write(data)
            except BrokenPipeError:
                pass
            finally:
                if proc.stdin:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=30)
                except Exception:
                    proc.kill()
                active_pacat[0] = None
        else:
            with wave.open(out, "wb") as wf:
                voice.synthesize_wav(text, wf)
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        sys.stdout.write(json.dumps({"ok": True, "aborted": abort_flag[0], "ms": ms}) + "\n")
        sys.stdout.flush()
    except Exception as exc:
        sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
        sys.stdout.flush()
)PY";

}  // namespace

class TtsCppNode final : public rclcpp::Node {
public:
    TtsCppNode() : Node("tts_node") {
        declare_parameter("piper_command", "piper");
        declare_parameter("tts_model_path", "");
        declare_parameter("tts_config_path", "");
        declare_parameter("output_device", "");
        declare_parameter("output_dir",
            std::string(std::getenv("ROS_HOME") ? std::getenv("ROS_HOME") : ".") + "/med_agent_runtime/audio");
        declare_parameter("persistent_worker", true);
        declare_parameter("stream_raw_playback", false);
        declare_parameter("max_cached_wavs", 16);
        declare_parameter("worker_timeout_ms", 15000);

        piper_ = get_parameter("piper_command").as_string();
        model_ = get_parameter("tts_model_path").as_string();
        config_ = get_parameter("tts_config_path").as_string();
        persistent_worker_enabled_ = get_parameter("persistent_worker").as_bool();
        stream_raw_playback_ = get_parameter("stream_raw_playback").as_bool();
        max_cached_wavs_ = static_cast<size_t>(std::max<int64_t>(2, get_parameter("max_cached_wavs").as_int()));
        worker_timeout_ms_ = static_cast<int>(std::max<int64_t>(2000, get_parameter("worker_timeout_ms").as_int()));

        if (model_.empty()) {
            if (const char* env = std::getenv("MED_AGENT_TTS_MODEL")) model_ = env;
        }
        if (piper_ == "piper") {
            if (const char* ws = std::getenv("MED_AGENT_WS")) {
                const auto candidate = fs::path(ws) / "med-agent/bin/piper";
                if (fs::is_regular_file(candidate)) piper_ = candidate.string();
            }
        }
        if (model_.empty()) {
            if (const char* ws = std::getenv("MED_AGENT_WS")) {
                const auto candidate = fs::path(ws) / "src/med_agent/MODELS/tts/zh/zh_CN-huayan-medium.onnx";
                if (fs::is_regular_file(candidate)) model_ = candidate.string();
            }
        }
        if (config_.empty() && !model_.empty() && fs::is_regular_file(model_ + ".json")) {
            config_ = model_ + ".json";
        }
        output_device_ = get_parameter("output_device").as_string();
        output_dir_ = get_parameter("output_dir").as_string();
        fs::create_directories(output_dir_);
        cleanup_orphan_temps();

        done_pub_ = create_publisher<String>("/tts_playback_done", 10);
        turn_done_pub_ = create_publisher<String>("/tts_turn_playback_done", 10);
        pause_pub_ = create_publisher<String>("/tts_pause_state", rclcpp::QoS(1).transient_local());
        volume_pub_ = create_publisher<String>("/tts_volume_state", rclcpp::QoS(1).transient_local());
        volume_pub_->publish(String().set__data("100"));

        text_sub_ = create_subscription<String>("/tts_text_input", 10,
            [this](String::ConstSharedPtr m) { enqueue_speak(m->data, true); });
        sentence_sub_ = create_subscription<String>("/tts_sentence_input", 40,
            [this](String::ConstSharedPtr m) { on_sentence(m->data); });
        control_sub_ = create_subscription<String>("/tts_control", 10,
            [this](String::ConstSharedPtr m) {
                if (m->data == "stop") stop();
                else if (m->data == "pause") pause_playback();
                else if (m->data == "resume") resume_playback();
            });
        volume_sub_ = create_subscription<String>("/tts_volume_control", 10,
            [this](String::ConstSharedPtr m) { volume_pub_->publish(*m); });

        if (!model_.empty() && persistent_worker_enabled_) {
            start_worker();
        }
        synth_thread_ = std::thread([this] { synth_loop(); });
        play_thread_ = std::thread([this] { play_loop(); });

        RCLCPP_INFO(get_logger(), "C++ Piper TTS node ready; model=%s worker=%s max_wavs=%zu",
                    model_.empty() ? "none" : model_.c_str(),
                    worker_alive() ? "warm-persistent" : "cli-fallback",
                    max_cached_wavs_);
    }

    ~TtsCppNode() override {
        running_.store(false);
        stop();
        synth_cv_.notify_all();
        play_cv_.notify_all();
        if (synth_thread_.joinable()) synth_thread_.join();
        if (play_thread_.joinable()) play_thread_.join();
        stop_worker();
    }

private:
    struct SynthItem {
        uint64_t generation = 0;
        uint64_t seq = 0;
        std::string turn_id;
        std::string text;
        std::string wav_path;
        bool is_stream = false;
    };

    struct PlayItem {
        uint64_t generation = 0;
        std::string turn_id;
        std::string wav_path;
        bool is_stream = false;
        bool dry_run = false;
    };

    void cleanup_orphan_temps() {
        std::error_code ec;
        for (const auto& entry : fs::directory_iterator(output_dir_, ec)) {
            if (!entry.is_regular_file()) continue;
            const auto name = entry.path().filename().string();
            if (name.size() > 4 && name.compare(name.size() - 4, 4, ".tmp") == 0) {
                fs::remove(entry.path(), ec);
            }
        }
    }

    void record_and_prune_wav(const std::string& wav_path) {
        std::lock_guard<std::mutex> lk(wav_ring_mutex_);
        recent_wavs_.push_back(wav_path);
        while (recent_wavs_.size() > max_cached_wavs_) {
            const auto oldest = recent_wavs_.front();
            recent_wavs_.pop_front();
            if (oldest != playing_wav_) {
                std::error_code ec;
                fs::remove(oldest, ec);
            }
        }
    }

    bool worker_alive() const {
#ifndef _WIN32
        return worker_pid_ > 0 && worker_in_ != nullptr && worker_out_ != nullptr;
#else
        return false;
#endif
    }

    bool read_worker_line(std::string& out, int timeout_ms) {
#ifndef _WIN32
        if (!worker_out_) return false;
        const int fd = ::fileno(worker_out_);
        struct pollfd pfd{};
        pfd.fd = fd;
        pfd.events = POLLIN;
        const int pr = ::poll(&pfd, 1, timeout_ms);
        if (pr <= 0 || !(pfd.revents & POLLIN)) return false;
        char buf[1024];
        if (!std::fgets(buf, sizeof(buf), worker_out_)) return false;
        out.assign(buf);
        return true;
#else
        (void)out; (void)timeout_ms;
        return false;
#endif
    }

    void start_worker() {
#ifndef _WIN32
        stop_worker();
        const auto py = find_piper_python(piper_);
        if (py.empty() || model_.empty()) return;
        int to_child[2]{-1, -1};
        int from_child[2]{-1, -1};
        if (::pipe(to_child) != 0) return;
        if (::pipe(from_child) != 0) {
            ::close(to_child[0]);
            ::close(to_child[1]);
            return;
        }
        const pid_t pid = ::fork();
        if (pid < 0) {
            ::close(to_child[0]); ::close(to_child[1]);
            ::close(from_child[0]); ::close(from_child[1]);
            return;
        }
        if (pid == 0) {
            ::dup2(to_child[0], STDIN_FILENO);
            ::dup2(from_child[1], STDOUT_FILENO);
            ::close(to_child[0]); ::close(to_child[1]);
            ::close(from_child[0]); ::close(from_child[1]);
            std::vector<char*> argv;
            argv.push_back(const_cast<char*>(py.c_str()));
            argv.push_back(const_cast<char*>("-u"));
            argv.push_back(const_cast<char*>("-c"));
            argv.push_back(const_cast<char*>(kPiperWorkerScript));
            argv.push_back(const_cast<char*>(model_.c_str()));
            if (!config_.empty()) argv.push_back(const_cast<char*>(config_.c_str()));
            argv.push_back(nullptr);
            ::execv(py.c_str(), argv.data());
            ::_exit(127);
        }
        ::close(to_child[0]);
        ::close(from_child[1]);
        worker_pid_ = pid;
        worker_in_ = ::fdopen(to_child[1], "w");
        worker_out_ = ::fdopen(from_child[0], "r");
        if (!worker_in_ || !worker_out_) {
            stop_worker();
            return;
        }
        std::string ready_line;
        if (!read_worker_line(ready_line, 20000)) {
            RCLCPP_WARN(get_logger(), "Persistent Piper worker timed out during startup; falling back to CLI");
            stop_worker();
            return;
        }
        RCLCPP_INFO(get_logger(), "Persistent Piper worker warmed up (pid=%d)", static_cast<int>(worker_pid_));
#endif
    }

    void stop_worker() {
#ifndef _WIN32
        if (worker_in_) { ::fclose(worker_in_); worker_in_ = nullptr; }
        if (worker_out_) { ::fclose(worker_out_); worker_out_ = nullptr; }
        if (worker_pid_ > 0) {
            ::kill(worker_pid_, SIGTERM);
            int status = 0;
            ::waitpid(worker_pid_, &status, 0);
            worker_pid_ = -1;
        }
#endif
    }

    bool synthesize_wav(const std::string& text, const std::string& wav_path, bool raw_play = false) {
        const std::string tmp_path = wav_path + ".tmp";
        auto finalize_wav = [&]() -> bool {
            if (!is_valid_wav(tmp_path)) {
                std::error_code ec;
                fs::remove(tmp_path, ec);
                RCLCPP_WARN(get_logger(), "Detected truncated/invalid WAV output; discarding %s", tmp_path.c_str());
                return false;
            }
            std::error_code ec;
            fs::rename(tmp_path, wav_path, ec);
            if (ec) {
                fs::remove(tmp_path, ec);
                return false;
            }
            record_and_prune_wav(wav_path);
            return true;
        };

#ifndef _WIN32
        if (worker_alive()) {
            Json::Value req;
            req["text"] = text;
            req["out"] = raw_play ? wav_path : tmp_path;
            req["raw_play"] = raw_play;
            req["device"] = output_device_;
            const auto line = compact_json(req) + "\n";
            if (std::fputs(line.c_str(), worker_in_) != EOF && std::fflush(worker_in_) == 0) {
                std::string resp;
                if (read_worker_line(resp, worker_timeout_ms_)) {
                    Json::Value parsed;
                    Json::CharReaderBuilder rb;
                    std::string err;
                    std::istringstream in(resp);
                    if (Json::parseFromStream(rb, in, &parsed, &err) && parsed.get("ok", false).asBool()) {
                        if (raw_play) return !parsed.get("aborted", false).asBool();
                        if (finalize_wav()) return true;
                    }
                }
            }
            RCLCPP_WARN(get_logger(), "Warm Piper worker stalled/failed; restarting and falling back");
            stop_worker();
            if (persistent_worker_enabled_) start_worker();
        }
#endif
        std::string cmd = piper_ + " --model " + shell_quote(model_);
        if (!config_.empty()) cmd += " --config " + shell_quote(config_);
        cmd += " --output_file " + shell_quote(tmp_path) + " <<< " + shell_quote(text);
        if (std::system(("bash -c " + shell_quote(cmd)).c_str()) != 0) {
            std::error_code ec;
            fs::remove(tmp_path, ec);
            return false;
        }
        return finalize_wav();
    }

    void play_wav(const std::string& wav_path, uint64_t gen) {
        if (generation_.load() != gen || !is_valid_wav(wav_path)) return;
        {
            std::lock_guard<std::mutex> lk(wav_ring_mutex_);
            playing_wav_ = wav_path;
        }
#ifndef _WIN32
        const char* custom_player = std::getenv("MED_AGENT_TTS_PLAYER");
        const pid_t pid = ::fork();
        if (pid == 0) {
            if (custom_player && custom_player[0] != '\0') {
                std::string cmd = std::string(custom_player) + " " + shell_quote(wav_path);
                ::execl("/bin/sh", "sh", "-c", cmd.c_str(), static_cast<char*>(nullptr));
            } else {
                std::vector<char*> argv;
                std::string dev_arg = "--device=" + output_device_;
                argv.push_back(const_cast<char*>("paplay"));
                if (!output_device_.empty()) argv.push_back(const_cast<char*>(dev_arg.c_str()));
                argv.push_back(const_cast<char*>(wav_path.c_str()));
                argv.push_back(nullptr);
                ::execvp("paplay", argv.data());
            }
            ::_exit(127);
        }
        if (pid > 0) {
            active_player_pid_.store(pid);
            if (generation_.load() != gen) {
                ::kill(pid, SIGCONT);
                ::kill(pid, SIGTERM);
            } else if (paused_.load()) {
                ::kill(pid, SIGSTOP);
            }
            int status = 0;
            ::waitpid(pid, &status, 0);
            pid_t expected = pid;
            active_player_pid_.compare_exchange_strong(expected, -1);
        }
#else
        (void)wav_path;
#endif
        {
            std::lock_guard<std::mutex> lk(wav_ring_mutex_);
            if (playing_wav_ == wav_path) playing_wav_.clear();
        }
    }

    void on_sentence(const std::string& s) {
        if (s.rfind("__STREAM_START__:", 0) == 0) {
            paused_.store(false);
            ++generation_;
            kill_active_player();
            clear_queues();
            pending_.store(0);
            stream_seq_.store(0);
            stream_ended_.store(false);
            std::lock_guard<std::mutex> lk(turn_mutex_);
            turn_ = s.substr(std::string("__STREAM_START__:").size());
            return;
        }
        if (s.rfind("__STREAM_END__:", 0) == 0) {
            std::string tid;
            {
                std::lock_guard<std::mutex> lk(turn_mutex_);
                turn_ = s.substr(std::string("__STREAM_END__:").size());
                tid = turn_;
            }
            stream_ended_.store(true);
            if (pending_.load() == 0) publish_turn("done", tid);
            return;
        }
        if (s.rfind("__STREAM_STOP__:", 0) == 0) {
            stop();
            return;
        }
        enqueue_speak(s, false);
    }

    void kill_active_player() {
#ifndef _WIN32
        const pid_t pid = active_player_pid_.load();
        if (pid > 0) {
            ::kill(pid, SIGCONT);
            ::kill(pid, SIGTERM);
        }
        if (stream_raw_playback_ && worker_pid_ > 0) {
            ::kill(worker_pid_, SIGUSR1);
        }
#endif
    }

    void pause_playback() {
        if (paused_.exchange(true)) return;
#ifndef _WIN32
        const pid_t pid = active_player_pid_.load();
        if (pid > 0) ::kill(pid, SIGSTOP);
#endif
        pause_pub_->publish(String().set__data("paused"));
    }

    void resume_playback() {
        if (!paused_.exchange(false)) return;
#ifndef _WIN32
        const pid_t pid = active_player_pid_.load();
        if (pid > 0) ::kill(pid, SIGCONT);
#endif
        play_cv_.notify_all();
        pause_pub_->publish(String().set__data("resumed"));
    }

    void clear_queues() {
        {
            std::lock_guard<std::mutex> lk(synth_mutex_);
            synth_queue_.clear();
        }
        {
            std::lock_guard<std::mutex> lk(play_mutex_);
            play_queue_.clear();
        }
    }

    void stop() {
        paused_.store(false);
        ++generation_;
        kill_active_player();
        clear_queues();
        play_cv_.notify_all();
        pause_pub_->publish(String().set__data("stop"));
        std::string tid;
        {
            std::lock_guard<std::mutex> lk(turn_mutex_);
            tid = turn_;
        }
        if (!tid.empty()) publish_turn("stopped", tid);
    }

    void publish_turn(const std::string& status, const std::string& id) {
        if (id.empty()) return;
        Json::Value v;
        v["status"] = status;
        v["turn_id"] = id;
        turn_done_pub_->publish(String().set__data(compact_json(v)));
    }

    void complete_sentence(uint64_t g, const std::string& turn_id) {
        if (g != generation_.load()) return;
        if (pending_.load() == 0) return;
        const auto left = --pending_;
        if (left == 0 && stream_ended_.load()) publish_turn("done", turn_id);
    }

    void enqueue_speak(const std::string& text, bool new_turn) {
        if (text.empty()) return;
        uint64_t g = 0;
        uint64_t seq = 0;
        std::string tid;
        if (new_turn) {
            paused_.store(false);
            g = ++generation_;
            kill_active_player();
            clear_queues();
            stream_seq_.store(0);
        } else {
            g = generation_.load();
            seq = stream_seq_.fetch_add(1);
            ++pending_;
            std::lock_guard<std::mutex> lk(turn_mutex_);
            tid = turn_;
        }
        const std::string fname = seq == 0
            ? ("tts_" + std::to_string(g) + ".wav")
            : ("tts_" + std::to_string(g) + "_" + std::to_string(seq) + ".wav");
        SynthItem item;
        item.generation = g;
        item.seq = seq;
        item.turn_id = tid;
        item.text = text;
        item.wav_path = (fs::path(output_dir_) / fname).string();
        item.is_stream = !new_turn;
        {
            std::lock_guard<std::mutex> lk(synth_mutex_);
            synth_queue_.push_back(std::move(item));
        }
        synth_cv_.notify_one();
    }

    void synth_loop() {
        while (running_.load()) {
            SynthItem item;
            {
                std::unique_lock<std::mutex> lk(synth_mutex_);
                synth_cv_.wait(lk, [this] { return !running_.load() || !synth_queue_.empty(); });
                if (!running_.load()) break;
                item = std::move(synth_queue_.front());
                synth_queue_.pop_front();
            }
            if (item.generation != generation_.load()) continue;
            if (model_.empty()) {
                RCLCPP_WARN(get_logger(), "tts_model_path is empty; dry-run completion");
                {
                    std::lock_guard<std::mutex> lk(play_mutex_);
                    play_queue_.push_back({item.generation, item.turn_id, {}, item.is_stream, true});
                }
                play_cv_.notify_one();
                continue;
            }
            const bool use_raw = stream_raw_playback_ && worker_alive() && std::getenv("MED_AGENT_TTS_PLAYER") == nullptr;
            if (!synthesize_wav(item.text, item.wav_path, use_raw) || item.generation != generation_.load()) {
                if (item.is_stream) complete_sentence(item.generation, item.turn_id);
                continue;
            }
            if (use_raw) {
                if (item.generation == generation_.load()) done_pub_->publish(String().set__data("done"));
                if (item.is_stream) complete_sentence(item.generation, item.turn_id);
                continue;
            }
            {
                std::lock_guard<std::mutex> lk(play_mutex_);
                play_queue_.push_back({item.generation, item.turn_id, item.wav_path, item.is_stream, false});
            }
            play_cv_.notify_one();
        }
    }

    void play_loop() {
        while (running_.load()) {
            PlayItem item;
            {
                std::unique_lock<std::mutex> lk(play_mutex_);
                play_cv_.wait(lk, [this] {
                    return !running_.load() || (!play_queue_.empty() && !paused_.load());
                });
                if (!running_.load()) break;
                if (paused_.load() || play_queue_.empty()) continue;
                item = std::move(play_queue_.front());
                play_queue_.pop_front();
            }
            if (item.generation != generation_.load()) continue;
            if (!item.dry_run) {
                play_wav(item.wav_path, item.generation);
            }
            if (item.generation == generation_.load()) {
                done_pub_->publish(String().set__data("done"));
            }
            if (item.is_stream) complete_sentence(item.generation, item.turn_id);
        }
    }

    std::string piper_, model_, config_, output_device_, output_dir_, turn_;
    bool persistent_worker_enabled_ = true;
    bool stream_raw_playback_ = false;
    size_t max_cached_wavs_ = 16;
    int worker_timeout_ms_ = 15000;
    std::atomic<bool> running_{true};
    std::atomic<bool> paused_{false};
    std::atomic<uint64_t> generation_{0};
    std::atomic<uint64_t> stream_seq_{0};
    std::atomic<size_t> pending_{0};
    std::atomic<bool> stream_ended_{false};

#ifndef _WIN32
    pid_t worker_pid_ = -1;
    FILE* worker_in_ = nullptr;
    FILE* worker_out_ = nullptr;
    std::atomic<pid_t> active_player_pid_{-1};
#endif

    std::mutex turn_mutex_;
    std::mutex wav_ring_mutex_;
    std::deque<std::string> recent_wavs_;
    std::string playing_wav_;

    std::mutex synth_mutex_;
    std::condition_variable synth_cv_;
    std::deque<SynthItem> synth_queue_;
    std::thread synth_thread_;

    std::mutex play_mutex_;
    std::condition_variable play_cv_;
    std::deque<PlayItem> play_queue_;
    std::thread play_thread_;

    rclcpp::Subscription<String>::SharedPtr text_sub_, sentence_sub_, control_sub_, volume_sub_;
    rclcpp::Publisher<String>::SharedPtr done_pub_, turn_done_pub_, pause_pub_, volume_pub_;
};

int main(int argc, char** argv) {
#ifndef _WIN32
    std::signal(SIGPIPE, SIG_IGN);
#endif
    rclcpp::init(argc, argv);
    rclcpp::spin(std::make_shared<TtsCppNode>());
    rclcpp::shutdown();
    return 0;
}
