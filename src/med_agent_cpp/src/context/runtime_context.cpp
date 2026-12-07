#include "med_agent_cpp/context/runtime_context.h"
#include <algorithm>
#include <cmath>
#include <regex>

namespace med_agent_cpp {

using Clock = std::chrono::steady_clock;
using TimePoint = Clock::time_point;

// ---- Construction / destruction ----

RuntimeContext::RuntimeContext(size_t max_memory_mb)
    : max_memory_bytes_(max_memory_mb * 1024 * 1024) {
    start_cleanup_thread();
}

RuntimeContext::~RuntimeContext() {
    stop_cleanup_thread();
}

// ---- Basic KV ----

void RuntimeContext::put(const std::string& key, const std::string& value, int ttl_seconds) {
    std::unique_lock lock(mutex_);
    Entry entry;
    entry.value = value;
    entry.last_access = Clock::now();
    if (ttl_seconds > 0) {
        entry.expires_at = Clock::now() + std::chrono::seconds(ttl_seconds);
    } else {
        entry.expires_at = TimePoint::max();  // never expires
    }
    store_[key] = std::move(entry);
}

std::optional<std::string> RuntimeContext::get(const std::string& key) {
    std::shared_lock lock(mutex_);
    auto it = store_.find(key);
    if (it == store_.end()) return std::nullopt;

    auto& entry = it->second;
    // Check TTL
    if (entry.expires_at != TimePoint::max() && Clock::now() > entry.expires_at) {
        return std::nullopt;
    }
    // Update LRU (mutable field, safe under shared_lock)
    entry.last_access = Clock::now();
    return entry.value;
}

bool RuntimeContext::remove(const std::string& key) {
    std::unique_lock lock(mutex_);
    return store_.erase(key) > 0;
}

bool RuntimeContext::exists(const std::string& key) {
    std::shared_lock lock(mutex_);
    auto it = store_.find(key);
    if (it == store_.end()) return false;
    if (it->second.expires_at != TimePoint::max() && Clock::now() > it->second.expires_at) {
        return false;
    }
    return true;
}

// ---- Atomic ops ----

std::string RuntimeContext::get_or(const std::string& key, const std::string& default_val) {
    auto v = get(key);
    return v.has_value() ? *v : default_val;
}

bool RuntimeContext::replace(const std::string& key,
                              const std::string& expected,
                              const std::string& new_val) {
    std::unique_lock lock(mutex_);
    auto it = store_.find(key);
    if (it == store_.end()) return false;

    auto& entry = it->second;
    // Check TTL
    if (entry.expires_at != TimePoint::max() && Clock::now() > entry.expires_at) {
        store_.erase(it);
        return false;
    }
    if (entry.value != expected) return false;

    entry.value = new_val;
    entry.last_access = Clock::now();
    return true;
}

// ---- Namespace helpers ----

std::string RuntimeContext::make_ns_key(const std::string& ns, const std::string& key) const {
    return ns + ":" + key;
}

void RuntimeContext::put_ns(const std::string& ns, const std::string& key,
                             const std::string& value, int ttl_seconds) {
    put(make_ns_key(ns, key), value, ttl_seconds);
}

std::optional<std::string> RuntimeContext::get_ns(const std::string& ns, const std::string& key) {
    return get(make_ns_key(ns, key));
}

std::vector<std::pair<std::string, std::string>> RuntimeContext::list_ns(const std::string& ns) {
    std::shared_lock lock(mutex_);
    std::string prefix = ns + ":";
    std::vector<std::pair<std::string, std::string>> items;
    auto now = Clock::now();

    for (auto it = store_.lower_bound(prefix); it != store_.end(); ++it) {
        if (it->first.compare(0, prefix.size(), prefix) != 0) break;
        if (it->second.expires_at == TimePoint::max() || now <= it->second.expires_at) {
            items.emplace_back(it->first.substr(prefix.size()), it->second.value);
        }
    }
    return items;
}

void RuntimeContext::clear_ns(const std::string& ns) {
    std::unique_lock lock(mutex_);
    std::string prefix = ns + ":";
    auto it = store_.lower_bound(prefix);
    while (it != store_.end() && it->first.compare(0, prefix.size(), prefix) == 0) {
        it = store_.erase(it);
    }
}

size_t RuntimeContext::ns_size(const std::string& ns) {
    std::shared_lock lock(mutex_);
    std::string prefix = ns + ":";
    size_t count = 0;
    auto now = Clock::now();
    for (auto it = store_.lower_bound(prefix);
         it != store_.end() && it->first.compare(0, prefix.size(), prefix) == 0;
         ++it) {
        if (it->second.expires_at == TimePoint::max() || now <= it->second.expires_at) {
            count++;
        }
    }
    return count;
}

// ---- Watch ----

bool RuntimeContext::pattern_match(const std::string& pattern, const std::string& key) const {
    // Convert glob-like pattern to regex: * → .*
    std::string regex_str;
    regex_str.reserve(pattern.size() + 4);
    regex_str += "^";
    for (char c : pattern) {
        if (c == '*') {
            regex_str += ".*";
        } else if (c == '.' || c == '^' || c == '$' || c == '\\' || c == '[' || c == ']'
                   || c == '(' || c == ')' || c == '+' || c == '{' || c == '}' || c == '|') {
            regex_str += '\\';
            regex_str += c;
        } else {
            regex_str += c;
        }
    }
    regex_str += "$";
    try {
        return std::regex_match(key, std::regex(regex_str));
    } catch (...) {
        return key == pattern;  // fallback to exact match
    }
}

int RuntimeContext::watch(const std::string& key_pattern, WatchCallback cb) {
    std::lock_guard lock(watcher_mutex_);
    int id = next_watch_id_++;
    watchers_.push_back({id, key_pattern, std::move(cb)});
    return id;
}

void RuntimeContext::unwatch(int watch_id) {
    std::lock_guard lock(watcher_mutex_);
    watchers_.erase(
        std::remove_if(watchers_.begin(), watchers_.end(),
                       [watch_id](const Watcher& w) { return w.id == watch_id; }),
        watchers_.end());
}

void RuntimeContext::notify_watchers(const std::string& key, const std::string& value) {
    std::lock_guard lock(watcher_mutex_);
    for (auto& w : watchers_) {
        if (pattern_match(w.pattern, key)) {
            w.callback(key, value);
        }
    }
}

// ---- Stats ----

size_t RuntimeContext::memory_bytes() const {
    std::shared_lock lock(mutex_);
    size_t total = 0;
    for (const auto& [key, entry] : store_) {
        total += estimate_entry_bytes(key, entry);
    }
    return total;
}

size_t RuntimeContext::entry_count() const {
    std::shared_lock lock(mutex_);
    return store_.size();
}

size_t RuntimeContext::estimate_entry_bytes(const std::string& key, const Entry& entry) const {
    // Key + value strings + struct overhead (~64 bytes per entry)
    return key.capacity() + entry.value.capacity() + 64;
}

// ---- Cleanup ----

void RuntimeContext::start_cleanup_thread() {
    running_.store(true);
    cleanup_thread_ = std::thread(&RuntimeContext::cleanup_loop, this);
}

void RuntimeContext::stop_cleanup_thread() {
    running_.store(false);
    if (cleanup_thread_.joinable()) {
        cleanup_thread_.join();
    }
}

void RuntimeContext::evict_lru(size_t target_bytes) {
    // Collect all entries with their last_access time
    std::vector<std::pair<TimePoint, std::string>> lru;
    {
        std::shared_lock lock(mutex_);
        lru.reserve(store_.size());
        for (const auto& [key, entry] : store_) {
            lru.emplace_back(entry.last_access, key);
        }
    }
    // Sort oldest first
    std::sort(lru.begin(), lru.end());

    {
        std::unique_lock lock(mutex_);
        size_t current = 0;
        for (const auto& [k, e] : store_) {
            current += estimate_entry_bytes(k, e);
        }

        for (const auto& [_, key] : lru) {
            if (current <= target_bytes) break;
            auto it = store_.find(key);
            if (it != store_.end()) {
                current -= estimate_entry_bytes(it->first, it->second);
                store_.erase(it);
            }
        }
    }
}

void RuntimeContext::cleanup_loop() {
    using namespace std::chrono_literals;
    while (running_.load()) {
        std::this_thread::sleep_for(10s);

        // 1. Remove expired entries
        {
            std::unique_lock lock(mutex_);
            auto now = Clock::now();
            auto it = store_.begin();
            while (it != store_.end()) {
                if (it->second.expires_at != TimePoint::max()
                    && now > it->second.expires_at) {
                    it = store_.erase(it);
                } else {
                    ++it;
                }
            }
        }

        // 2. LRU eviction if over memory limit
        size_t used = memory_bytes();
        if (used > max_memory_bytes_) {
            size_t target = std::max(max_memory_bytes_ / 2, max_memory_bytes_ - used + used / 4);
            evict_lru(target);
        }
    }
}

}  // namespace med_agent_cpp
