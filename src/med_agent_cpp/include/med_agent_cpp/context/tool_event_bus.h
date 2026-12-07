#pragma once
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <functional>
#include <future>
#include <map>
#include <memory>
#include <mutex>
#include <queue>
#include <shared_mutex>
#include <string>
#include <thread>
#include <vector>

namespace med_agent_cpp {

struct ToolEvent {
    std::string tool_name;
    std::string payload;       // JSON args string
    std::string event_id;      // unique ID for tracking
    std::string result;        // filled by handler on completion
    bool completed = false;
    bool success = false;
    std::chrono::steady_clock::time_point fired_at;
};

// Handler type: returns result JSON string (empty = no result)
using ToolHandler = std::function<std::string(ToolEvent& event)>;

class ToolEventBus {
public:
    ToolEventBus(size_t worker_threads = 4);
    ~ToolEventBus();

    ToolEventBus(const ToolEventBus&) = delete;
    ToolEventBus& operator=(const ToolEventBus&) = delete;

    // ---- Subscribe ----
    // Register a handler for a tool name. Multiple handlers per tool allowed.
    // Handler is called from a worker thread when the tool is fired.
    void subscribe(const std::string& tool_name, ToolHandler handler);

    // ---- Fire (fire-and-forget) ----
    // Queue an event and return immediately. Handlers run asynchronously.
    void fire(const std::string& tool_name, const std::string& payload_json);

    // ---- Fire and wait ----
    // Fire an event, block until handler(s) complete, return result JSON.
    std::string fire_and_wait(const std::string& tool_name,
                              const std::string& payload_json,
                              int timeout_ms = 30000);

    // ---- Fire batch ----
    // Fire multiple events concurrently, wait for all to complete.
    std::vector<std::string> fire_batch(
        const std::vector<std::pair<std::string, std::string>>& events,
        int timeout_ms = 30000);

    // ---- Query ----
    size_t pending_count() const;
    size_t total_fired() const { return total_fired_.load(); }
    size_t total_completed() const { return total_completed_.load(); }

    // ---- Stats ----
    struct ToolStats {
        std::string tool_name;
        size_t fired = 0;
        size_t completed = 0;
        size_t errors = 0;
        double avg_latency_ms = 0.0;
    };
    std::vector<ToolStats> get_stats() const;

private:
    struct PendingEvent {
        std::shared_ptr<ToolEvent> event;
        std::shared_ptr<std::promise<void>> done;
    };

    // Per-tool data
    struct ToolSlot {
        std::vector<ToolHandler> handlers;
        std::queue<PendingEvent> queue;
        std::unique_ptr<std::condition_variable> cv;
        std::unique_ptr<std::mutex> mtx;
    };

    mutable std::shared_mutex slots_mutex_;
    std::map<std::string, std::unique_ptr<ToolSlot>> slots_;

    // Worker thread pool
    std::vector<std::thread> workers_;
    std::atomic<bool> running_{true};

    // Global event queue for worker wake-up
    std::queue<std::pair<std::string, std::shared_ptr<PendingEvent>>> global_queue_;
    mutable std::mutex global_mutex_;
    std::condition_variable global_cv_;

    // Stats
    mutable std::mutex stats_mutex_;
    std::map<std::string, ToolStats> stats_;
    std::atomic<size_t> total_fired_{0};
    std::atomic<size_t> total_completed_{0};

    uint64_t next_event_id();

    ToolSlot* get_or_create_slot(const std::string& tool_name);
    void dispatch_event(ToolSlot* slot, const std::shared_ptr<ToolEvent>& event,
                        const std::shared_ptr<std::promise<void>>& done);
    void worker_loop();
};

}  // namespace med_agent_cpp
