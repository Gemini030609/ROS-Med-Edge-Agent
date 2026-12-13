#pragma once
#include <regex>
#include <string>
#include <utility>

namespace med_agent_cpp {

// C++ equivalent of asr_node.py WAKE_PATTERNS + _strip_wake_prefix
// Returns (wake_word, remainder) or ("", "") if no match
inline std::pair<std::string, std::string> strip_wake_prefix(const std::string& text) {
    static const std::string patterns[] = {
        R"(你[[:space:]]*好[[:space:]]*你[[:space:]]*好)",
        R"(您[[:space:]]*好[[:space:]]*您[[:space:]]*好)",
        R"(嘿.*助手)",       // 嘿.*助手
        R"(小.*助手)",       // 小.*助手
        R"(hi.*assistant)",
        R"(hello.*assistant)",
    };

    std::string clean = text;
    // Trim leading/trailing whitespace
    while (!clean.empty() && (clean.front() == ' ' || clean.front() == '\t'))
        clean.erase(0, 1);
    while (!clean.empty() && (clean.back() == ' ' || clean.back() == '\t'))
        clean.pop_back();

    for (const auto& pat_str : patterns) {
        std::regex pat(pat_str, std::regex_constants::icase);
        std::smatch m;
        if (std::regex_search(clean, m, pat)) {
            if (m.position() == 0) {
                std::string wake = m.str();
                std::string remainder = clean.substr(m.length());
                // Trim remainder
                while (!remainder.empty() && (remainder.front() == ' ' || remainder.front() == '\t'))
                    remainder.erase(0, 1);
                return {wake, remainder};
            }
        }
    }
    return {"", ""};
}

// Vosk inserts spaces between Chinese words. Drop those spaces so later
// rules see the same phrase a person typed.
inline std::string compact_cjk_spaces(const std::string& text) {
    std::string out;
    out.reserve(text.size());
    for (size_t index = 0; index < text.size(); ++index) {
        if (text[index] == ' ' && !out.empty() && index + 1 < text.size() &&
            static_cast<unsigned char>(out.back()) >= 0x80 &&
            static_cast<unsigned char>(text[index + 1]) >= 0x80) {
            continue;
        }
        out.push_back(text[index]);
    }
    return out;
}

// The small Chinese model repeatedly hears the reminder object 喝水 as 和谁.
// Only rewrite that pair when it is the whole remainder of a reminder.
inline std::string repair_reminder_homophone(std::string text) {
    if (text.find("提醒") == std::string::npos) return text;
    const std::string heard = "和谁";
    if (text.size() >= heard.size() &&
        text.compare(text.size() - heard.size(), heard.size(), heard) == 0) {
        text.replace(text.size() - heard.size(), heard.size(), "喝水");
    }
    return text;
}

}  // namespace med_agent_cpp
