#pragma once
#include <atomic>
#include <chrono>
#include <functional>
#include <map>
#include <mutex>
#include <optional>
#include <shared_mutex>
#include <string>
#include <thread>
#include <vector>

namespace med_agent_cpp {

class RuntimeContext {
public:
    static constexpr size_t kDefaultMaxMemoryMB = 32;

    explicit RuntimeContext(size_t max_memory_mb = kDefaultMaxMemoryMB);
    ~RuntimeContext();

    RuntimeContext(const RuntimeContext&) = delete;
    RuntimeContext& operator=(const RuntimeContext&) = delete;

    // ---- Basic KV ----
    void put(const std::string& key, const std::string& value, int ttl_seconds = 0);
    std::optional<std::string> get(const std::string& key);
    bool remove(const std::string& key);
    bool exists(const std::string& key);

    // ---- Atomic ops ----
    std::string get_or(const std::string& key, const std::string& default_val);
    bool replace(const std::string& key,
                 const std::string& expected,
                 const std::string& new_val);

    // ---- Namespace helpers (ns:key convention) ----
    void put_ns(const std::string& ns, const std::string& key,
                const std::string& value, int ttl_seconds = 0);
    std::optional<std::string> get_ns(const std::string& ns, const std::string& key);
    std::vector<std::pair<std::string, std::string>> list_ns(const std::string& ns);
    void clear_ns(const std::string& ns);
    size_t ns_size(const std::string& ns);

    // ---- Watch / change notification ----
    using WatchCallback = std::function<void(const std::string& key,
                                              const std::string& value)>;
    int watch(const std::string& key_pattern, WatchCallback cb);
    void unwatch(int watch_id);

    // ---- Stats ----
    size_t memory_bytes() const;
    size_t entry_count() const;

    // ---- Lifecycle ----
    void start_cleanup_thread();
    void stop_cleanup_thread();

private:
    struct Entry {
        std::string value;
        std::chrono::steady_clock::time_point expires_at;
        mutable std::chrono::steady_clock::time_point last_access;
    };

    struct Watcher {
        int id;
        std::string pattern;
        WatchCallback callback;
    };

    mutable std::shared_mutex mutex_;
    std::map<std::string, Entry> store_;
    size_t max_memory_bytes_;
    std::atomic<bool> running_{false};
    std::thread cleanup_thread_;

    // Watchers are protected by a separate mutex to avoid deadlocks during notification
    std::mutex watcher_mutex_;
    std::vector<Watcher> watchers_;
    int next_watch_id_ = 1;

    bool pattern_match(const std::string& pattern, const std::string& key) const;
    void notify_watchers(const std::string& key, const std::string& value);
    void cleanup_loop();
    void evict_lru(size_t target_bytes);
    size_t estimate_entry_bytes(const std::string& key, const Entry& entry) const;
    std::string make_ns_key(const std::string& ns, const std::string& key) const;
};

}  // namespace med_agent_cpp
