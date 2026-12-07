#pragma once

#include <algorithm>
#include <cctype>
#include <string>
#include <unordered_set>

namespace med_agent_cpp {

inline std::string normalize_voice_text(std::string text) {
    text.erase(std::remove_if(text.begin(), text.end(), [](unsigned char ch) {
        return std::isspace(ch) || ch == ',' || ch == '.' || ch == '?' || ch == '!';
    }), text.end());
    for (const std::string mark : {"，", "。", "？", "！", "、"}) {
        size_t pos = 0;
        while ((pos = text.find(mark, pos)) != std::string::npos)
            text.erase(pos, mark.size());
    }
    std::transform(text.begin(), text.end(), text.begin(), [](unsigned char ch) {
        return static_cast<char>(std::tolower(ch));
    });
    return text;
}

inline bool is_meaningful_barge_in(const std::string& text,
                                   const std::string& recent_tts_text) {
    const auto clean = normalize_voice_text(text);
    auto question = recent_tts_text;
    while (!question.empty() && std::isspace(static_cast<unsigned char>(question.back())))
        question.pop_back();
    const bool just_asked = (!question.empty() && question.back() == '?') ||
        (question.size() >= 3 && question.compare(question.size() - 3, 3, "？") == 0);
    if (just_asked
            && (clean == "嗯" || clean == "好的" || clean == "可以" || clean == "对"))
        return true;
    static const std::unordered_set<std::string> commands = {
        "停", "停止", "等等", "等一下", "取消", "不要", "stop", "wait",
        "继续", "接着说", "为什么", "然后呢"};
    if (commands.count(clean)) return true;
    static const std::unordered_set<std::string> backchannels = {
        "嗯", "嗯嗯", "啊", "哦", "呃", "唔", "唉", "哈哈", "呵呵",
        "hm", "hmm", "uh", "um"};
    // Vosk may produce a two-character fragment from noise. Require three Han
    // characters for an unconstrained utterance; short explicit commands above
    // remain available. This is a byte threshold for UTF-8 Chinese, not a
    // language or intent classifier.
    if (clean.empty() || backchannels.count(clean) || clean.size() < 9) return false;
    const auto spoken = normalize_voice_text(recent_tts_text);
    if (clean.size() >= 9 && spoken.find(clean) != std::string::npos) return false;
    return true;
}

}  // namespace med_agent_cpp
