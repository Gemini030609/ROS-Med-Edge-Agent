#include "med_agent_cpp/context/tool_event_bus.h"
#include <algorithm>
#include <cmath>
#include <sstream>

namespace med_agent_cpp {

using Clock = std::chrono::steady_clock;

static uint64_t g_event_counter = 0;

uint64_t ToolEventBus::next_event_id() {
    return ++g_event_counter;
}

ToolEventBus::ToolEventBus(size_t worker_threads) {
    for (size_t i = 0; i < worker_threads; ++i) {
        workers_.emplace_back(&ToolEventBus::worker_loop, this);
    }
}

ToolEventBus::~ToolEventBus() {
    running_.store(false);
    global_cv_.notify_all();
    for (auto& w : workers_) {
        if (w.joinable()) w.join();
    }
}

void ToolEventBus::subscribe(const std::string& tool_name, ToolHandler handler) {
    std::unique_lock lock(slots_mutex_);
    auto& slot = slots_[tool_name];
    if (!slot) {
        slot = std::make_unique<ToolSlot>();
        slot->cv = std::make_unique<std::condition_variable>();
        slot->mtx = std::make_unique<std::mutex>();
    }
    slot->handlers.push_back(std::move(handler));
}

ToolEventBus::ToolSlot* ToolEventBus::get_or_create_slot(const std::string& tool_name) {
    std::unique_lock lock(slots_mutex_);
    auto& slot = slots_[tool_name];
    if (!slot) {
        slot = std::make_unique<ToolSlot>();
        slot->cv = std::make_unique<std::condition_variable>();
        slot->mtx = std::make_unique<std::mutex>();
    }
    return slot.get();
}

void ToolEventBus::fire(const std::string& tool_name, const std::string& payload_json) {
    auto event = std::make_shared<ToolEvent>();
    event->tool_name = tool_name;
    event->payload = payload_json;
    event->event_id = std::to_string(next_event_id());
    event->fired_at = Clock::now();

    auto done = std::make_shared<std::promise<void>>();
    auto pending = std::make_shared<PendingEvent>(PendingEvent{event, done});

    // Update stats
    {
        std::lock_guard lk(stats_mutex_);
        auto& s = stats_[tool_name];
        s.tool_name = tool_name;
        s.fired++;
    }
    total_fired_.fetch_add(1);

    // Push to global queue and wake a worker
    {
        std::lock_guard lk(global_mutex_);
        global_queue_.push({tool_name, pending});
    }
    global_cv_.notify_one();

    // Fire-and-forget: detach a thread to wait for completion and clean up
    std::thread([done, event, this]() mutable {
        done->get_future().wait();
        total_completed_.fetch_add(1);
        auto elapsed = std::chrono::duration_cast<std::chrono::microseconds>(
            Clock::now() - event->fired_at).count() / 1000.0;

        std::lock_guard lk(stats_mutex_);
        auto& s = stats_[event->tool_name];
        s.completed++;
        if (!event->success) s.errors++;
        // Exponential moving average
        if (s.avg_latency_ms == 0.0) {
            s.avg_latency_ms = elapsed;
        } else {
            s.avg_latency_ms = s.avg_latency_ms * 0.9 + elapsed * 0.1;
        }
    }).detach();
}

std::string ToolEventBus::fire_and_wait(const std::string& tool_name,
                                         const std::string& payload_json,
                                         int timeout_ms) {
    auto event = std::make_shared<ToolEvent>();
    event->tool_name = tool_name;
    event->payload = payload_json;
    event->event_id = std::to_string(next_event_id());
    event->fired_at = Clock::now();

    auto done = std::make_shared<std::promise<void>>();
    auto future = done->get_future();
    auto pending = std::make_shared<PendingEvent>(PendingEvent{event, done});

    {
        std::lock_guard lk(stats_mutex_);
        auto& s = stats_[tool_name];
        s.tool_name = tool_name;
        s.fired++;
    }
    total_fired_.fetch_add(1);

    {
        std::lock_guard lk(global_mutex_);
        global_queue_.push({tool_name, pending});
    }
    global_cv_.notify_one();

    // Wait with timeout
    auto status = future.wait_for(std::chrono::milliseconds(timeout_ms));
    if (status == std::future_status::timeout) {
        event->result = R"({"error": "timeout"})";
        event->success = false;
    }

    total_completed_.fetch_add(1);
    {
        std::lock_guard lk(stats_mutex_);
        auto& s = stats_[tool_name];
        s.completed++;
        if (!event->success) s.errors++;
    }

    return event->result.empty() ? "{}" : event->result;
}

std::vector<std::string> ToolEventBus::fire_batch(
    const std::vector<std::pair<std::string, std::string>>& events,
    int timeout_ms) {
    if (events.empty()) return {};

    std::vector<std::shared_ptr<ToolEvent>> event_objs;
    std::vector<std::future<void>> futures;
    event_objs.reserve(events.size());
    futures.reserve(events.size());

    for (const auto& [tool_name, payload] : events) {
        auto event = std::make_shared<ToolEvent>();
        event->tool_name = tool_name;
        event->payload = payload;
        event->event_id = std::to_string(next_event_id());
        event->fired_at = Clock::now();

        auto done = std::make_shared<std::promise<void>>();
        futures.push_back(done->get_future());
        auto pending = std::make_shared<PendingEvent>(PendingEvent{event, done});

        {
            std::lock_guard lk(stats_mutex_);
            auto& s = stats_[tool_name];
            s.tool_name = tool_name;
            s.fired++;
        }
        total_fired_.fetch_add(1);

        {
            std::lock_guard lk(global_mutex_);
            global_queue_.push({tool_name, pending});
        }

        event_objs.push_back(event);
    }
    global_cv_.notify_all();

    // Wait for all
    for (size_t i = 0; i < futures.size(); ++i) {
        auto status = futures[i].wait_for(std::chrono::milliseconds(timeout_ms));
        if (status == std::future_status::timeout) {
            event_objs[i]->result = R"({"error": "timeout"})";
            event_objs[i]->success = false;
        }
        total_completed_.fetch_add(1);
    }

    std::vector<std::string> results;
    results.reserve(event_objs.size());
    for (auto& ev : event_objs) {
        results.push_back(ev->result.empty() ? "{}" : ev->result);
    }
    return results;
}

size_t ToolEventBus::pending_count() const {
    std::lock_guard lk(global_mutex_);
    return global_queue_.size();
}

std::vector<ToolEventBus::ToolStats> ToolEventBus::get_stats() const {
    std::lock_guard lk(stats_mutex_);
    std::vector<ToolStats> result;
    result.reserve(stats_.size());
    for (const auto& [_, s] : stats_) {
        result.push_back(s);
    }
    std::sort(result.begin(), result.end(),
              [](const ToolStats& a, const ToolStats& b) { return a.fired > b.fired; });
    return result;
}

void ToolEventBus::dispatch_event(ToolSlot* slot,
                                   const std::shared_ptr<ToolEvent>& event,
                                   const std::shared_ptr<std::promise<void>>& done) {
    if (!slot || slot->handlers.empty()) {
        event->success = false;
        event->result = R"({"error": "no handler registered for )"
                        + event->tool_name + R"("})";
        if (done) done->set_value();
        return;
    }

    // Call all handlers, use first non-empty result
    bool all_ok = true;
    for (auto& handler : slot->handlers) {
        try {
            std::string r = handler(*event);
            if (!r.empty() && event->result.empty()) {
                event->result = std::move(r);
            }
        } catch (...) {
            all_ok = false;
        }
    }
    event->completed = true;
    event->success = all_ok;
    fprintf(stderr, "[dispatch_event] %s result='%s' success=%d\n",
            event->tool_name.c_str(), event->result.c_str(), event->success);

    // Notify per-tool waiters
    slot->cv->notify_all();

    if (done) done->set_value();
}

void ToolEventBus::worker_loop() {
    while (running_.load()) {
        std::shared_ptr<PendingEvent> pending;

        {
            std::unique_lock lk(global_mutex_);
            global_cv_.wait(lk, [this] {
                return !global_queue_.empty() || !running_.load();
            });

            if (!running_.load()) return;

            if (!global_queue_.empty()) {
                pending = global_queue_.front().second;
                global_queue_.pop();
            }
        }

        if (!pending || !pending->event) continue;

        // Dispatch to the tool's slot
        ToolSlot* slot = get_or_create_slot(pending->event->tool_name);
        dispatch_event(slot, pending->event, pending->done);
    }
}

}  // namespace med_agent_cpp
