#include "med_agent_cpp/continuity/patent_runtime.h"

#include <openssl/evp.h>

#include <algorithm>
#include <cctype>
#include <chrono>
#include <set>
#include <filesystem>
#include <fstream>
#include <iomanip>
#ifndef _WIN32
#include <fcntl.h>
#include <unistd.h>
#endif
#include <random>
#include <regex>
#include <sstream>
#include <utility>

namespace fs = std::filesystem;

namespace med_agent_cpp {
namespace {

std::string now_iso() {
    const auto now = std::chrono::system_clock::now();
    const auto tt = std::chrono::system_clock::to_time_t(now);
    std::tm local{};
#ifdef _WIN32
    localtime_s(&local, &tt);
#else
    localtime_r(&tt, &local);
#endif
    std::ostringstream out;
    out << std::put_time(&local, "%Y-%m-%dT%H:%M:%S");
    return out.str();
}

double now_sec() {
    return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}

std::string short_id(const char* prefix) {
    std::mt19937 rng{std::random_device{}()};
    std::ostringstream out;
    out << prefix << std::hex << rng();
    return out.str();
}

bool contains(const std::string& text, const std::string& token) {
    return text.find(token) != std::string::npos;
}

int slot(const Json::Value& vector, const char* name) {
    return vector.get(name, 0).asInt();
}

bool dominates(const Json::Value& left, const Json::Value& right) {
    const int le = slot(left, "edge");
    const int lc = slot(left, "cloud");
    const int re = slot(right, "edge");
    const int rc = slot(right, "cloud");
    return le >= re && lc >= rc && (le > re || lc > rc);
}

bool contains_street_address(const std::string& text) {
    for (const char* mark : {"路", "街", "巷", "道"}) {
        for (auto pos = text.find(mark); pos != std::string::npos; pos = text.find(mark, pos + std::char_traits<char>::length(mark))) {
            const auto end = text.find("号", pos);
            if (end != std::string::npos && end > pos && end - pos <= 18) return true;
        }
    }
    return false;
}

}  // namespace

bool is_local_emergency(const std::string& text) {
    for (const char* word : {"胸痛", "喘不上气", "呼吸困难", "中风", "大出血", "出血", "说不出话",
                             "昏迷", "晕倒", "急救", "自杀"}) {
        if (contains(text, word)) return true;
    }
    return contains(text, "半边") && contains(text, "麻");
}

std::string classify_intent(const std::string& text) {
    if (is_local_emergency(text)) return "emergency";
    if (contains(text, "拍照") || contains(text, "皮肤") || contains(text, "皮疹")) return "skin_check";
    if ((contains(text, "提醒") || contains(text, "闹钟")) &&
        (contains(text, "点") || contains(text, "早上") || contains(text, "晚上") || contains(text, "中午"))) {
        return "reminder_set";
    }
    if (contains(text, "周报") || contains(text, "总结") || contains(text, "对比分析") || contains(text, "综合分析")) {
        return "health_report";
    }
    return "general_chat";
}

RouteDecision decide_route(const std::string& text, const std::string& intent,
                           int action_count, const std::string& network, bool has_media) {
    double score = 0.30;
    if (intent == "reminder_set" || intent == "emergency" || intent == "skin_check") score = 0.0;
    else if (intent == "health_report") score = 0.45;
    size_t chars = 0;
    for (size_t i = 0; i < text.size();) {
        const auto c = static_cast<unsigned char>(text[i]);
        const size_t width = c < 0x80 ? 1 : ((c & 0xE0) == 0xC0 ? 2 : ((c & 0xF0) == 0xE0 ? 3 : 4));
        i += width;
        ++chars;
    }
    const bool long80 = chars > 80;
    const bool long160 = chars > 160;
    const bool multi = action_count >= 2;
    const bool complex = contains(text, "总结") || contains(text, "周报") || contains(text, "对比分析") ||
                         contains(text, "综合分析") || contains(text, "详细解释") || contains(text, "为什么");
    const bool simple = contains(text, "提醒") || contains(text, "几点");
    const bool multihop = contains(text, "如果") || contains(text, "假如") || contains(text, "一方面");
    score += (long80 ? 0.20 : 0.0) + (long160 ? 0.15 : 0.0) + (multi ? 0.20 : 0.0) +
             (complex ? 0.35 : 0.0) - (simple ? 0.25 : 0.0) + (multihop ? 0.15 : 0.0);
    if (score < 0.0) score = 0.0;
    if (score > 1.0) score = 1.0;
    const auto below = [](double value, double bound) { return value < bound - 1e-6; };

    int privacy_score = 0;
    const bool media = has_media || text.find("/home/") != std::string::npos ||
                       text.find("/tmp/") != std::string::npos || text.find("data:image") != std::string::npos ||
                       text.find(";base64,") != std::string::npos || text.find("file://") != std::string::npos;
    if (media) privacy_score = 5;
    if (text.find("识别结果") != std::string::npos || text.find("原始识别") != std::string::npos ||
        text.find("编码内容") != std::string::npos) privacy_score += 3;
    if (text.find("身份证") != std::string::npos || text.find("手机") != std::string::npos ||
        text.find('@') != std::string::npos || text.find("病历") != std::string::npos ||
        text.find("住院号") != std::string::npos || text.find("医保") != std::string::npos) privacy_score += 3;
    if (text.find("我叫") != std::string::npos || text.find("患者") != std::string::npos ||
        text.find("姓名") != std::string::npos) privacy_score += 2;
    if (const auto self = text.find("我是"); self != std::string::npos) {
        const auto next = self + std::string("我是").size();
        const bool function_word = text.compare(next, 3, "不") == 0 || text.compare(next, 3, "没") == 0 ||
                                   text.compare(next, 3, "在") == 0 || text.compare(next, 3, "要") == 0 ||
                                   text.compare(next, 3, "该") == 0 || text.compare(next, 3, "想") == 0;
        if (!function_word) privacy_score += 2;
    }
    if (contains_street_address(text)) privacy_score += 2;
    if (text.find("mg") != std::string::npos || text.find("毫克") != std::string::npos ||
        text.find("血压") != std::string::npos || text.find("血糖") != std::string::npos ||
        text.find("心率") != std::string::npos) privacy_score += 1;
    if (intent == "skin_check" || intent == "health_report") privacy_score += 1;
    std::string privacy = "low";
    if (media || privacy_score >= 5) privacy = "critical";
    else if (privacy_score >= 3) privacy = "high";
    else if (privacy_score >= 1) privacy = "medium";

    const bool weak = network == "weak" || network == "offline";
    const bool good = network == "good" || network == "excellent";
    RouteDecision decision;
    decision.score = score;
    decision.complexity = below(score, 0.35) ? "simple" : (below(score, 0.65) ? "medium" : "complex");
    decision.privacy = privacy;
    decision.network = network;
    decision.allow_cloud = good;
    decision.force_local = privacy == "critical" || weak ||
                           intent == "reminder_set" || intent == "emergency" || intent == "skin_check" ||
                           decision.complexity == "simple";
    if (privacy == "critical" || weak || decision.force_local) {
        decision.target = "local";
        decision.reason = privacy == "critical" ? "隐私关键，只接通本地大脑" :
                          (weak ? "网络不可用，强制本地" : "快环或简单意图本地闭环");
        decision.require_sanitize = false;
        return decision;
    }
    if (decision.complexity == "complex" && good) {
        decision.target = "cloud";
        decision.reason = "复杂咨询且网络可用，上云前经过隐私屏障";
        decision.require_sanitize = true;
        decision.force_local = false;
        return decision;
    }
    if (decision.complexity == "medium" && privacy == "low" && network == "excellent") {
        decision.target = "cloud";
        decision.reason = "中等复杂度、低隐私且优网，上云前经过隐私屏障";
        decision.require_sanitize = true;
        decision.force_local = false;
        return decision;
    }
    decision.target = "local";
    decision.reason = "默认端侧推理";
    return decision;
}

struct DoseRule {
    std::string name;
    int max_single = 0;
    int max_daily = 0;
};

const std::vector<DoseRule>& dose_rules() {
    static std::vector<DoseRule> rules;
    static bool loaded = false;
    if (loaded) return rules;
    loaded = true;
    const char* root = std::getenv("MED_AGENT_WS");
    if (root == nullptr || root[0] == '\0') return rules;
    std::ifstream input(fs::path(root) / "src/med_agent/config/medication_safety_rules.json");
    Json::Value document;
    Json::CharReaderBuilder builder;
    std::string errors;
    if (!Json::parseFromStream(builder, input, &document, &errors) || !document["drugs"].isObject()) return rules;
    for (const auto& name : document["drugs"].getMemberNames()) {
        const auto& drug = document["drugs"][name];
        const int limit = drug.get("max_single_dose_mg", 0).asInt();
        const int daily = drug.get("max_daily_dose_mg", 0).asInt();
        if (limit <= 0 && daily <= 0) continue;
        rules.push_back({name, limit, daily});
        for (const auto& alias : drug.get("aliases", Json::arrayValue)) {
            if (alias.isString() && !alias.asString().empty()) rules.push_back({alias.asString(), limit, daily});
        }
    }
    return rules;
}

int chinese_integer(const std::string& token) {
    int total = 0;
    int current = 0;
    bool any = false;
    bool saw_hundred = false;
    bool saw_ten = false;
    bool saw_zero = false;
    for (size_t index = 0; index + 3 <= token.size(); index += 3) {
        const auto glyph = token.substr(index, 3);
        int digit = -1;
        if (glyph == "一") digit = 1;
        else if (glyph == "二" || glyph == "两") digit = 2;
        else if (glyph == "三") digit = 3;
        else if (glyph == "四") digit = 4;
        else if (glyph == "五") digit = 5;
        else if (glyph == "六") digit = 6;
        else if (glyph == "七") digit = 7;
        else if (glyph == "八") digit = 8;
        else if (glyph == "九") digit = 9;
        else if (glyph == "零" || glyph == "〇") {
            saw_zero = true;
            any = true;
            continue;
        } else if (glyph == "十") {
            total += (current == 0 ? 1 : current) * 10;
            current = 0;
            saw_ten = true;
            any = true;
            continue;
        } else if (glyph == "百") {
            total += (current == 0 ? 1 : current) * 100;
            current = 0;
            saw_hundred = true;
            any = true;
            continue;
        } else {
            return -1;
        }
        current = current * 10 + digit;
        any = true;
    }
    if (!any || token.size() % 3 != 0) return -1;
    if (saw_hundred && !saw_ten && !saw_zero && current >= 1 && current <= 9) {
        total += current * 10;
        current = 0;
    }
    return total + current;
}

double chinese_decimal(const std::string& token) {
    const auto dot = token.find("点");
    if (dot == std::string::npos) {
        const int whole = chinese_integer(token);
        return whole < 0 ? -1.0 : static_cast<double>(whole);
    }
    const int whole = dot == 0 ? 0 : chinese_integer(token.substr(0, dot));
    if (whole < 0) return -1.0;
    double scale = 1.0;
    double fraction = 0.0;
    for (size_t index = dot + std::string("点").size(); index + 3 <= token.size(); index += 3) {
        const auto glyph = token.substr(index, 3);
        int digit = -1;
        if (glyph == "一") digit = 1;
        else if (glyph == "二" || glyph == "两") digit = 2;
        else if (glyph == "三") digit = 3;
        else if (glyph == "四") digit = 4;
        else if (glyph == "五") digit = 5;
        else if (glyph == "六") digit = 6;
        else if (glyph == "七") digit = 7;
        else if (glyph == "八") digit = 8;
        else if (glyph == "九") digit = 9;
        else if (glyph == "零" || glyph == "〇") digit = 0;
        else return -1.0;
        scale /= 10.0;
        fraction += static_cast<double>(digit) * scale;
    }
    return static_cast<double>(whole) + fraction;
}

int chinese_milligrams(const std::string& token) {
    const double value = chinese_decimal(token);
    if (value < 0) return -1;
    return static_cast<int>(value + 0.5);
}

int spoken_frequency(const std::string& slice) {
    const std::pair<const char*, int> counts[] = {
        {"一", 1}, {"二", 2}, {"两", 2}, {"三", 3}, {"四", 4}, {"五", 5}, {"六", 6}};
    for (const char* marker : {"一天", "每日"}) {
        for (const auto& item : counts) {
            if (slice.find(std::string(marker) + item.first + "次") != std::string::npos) return item.second;
        }
        std::smatch match;
        if (std::regex_search(slice, match, std::regex(std::string(marker) + "\\s*([0-9]+)\\s*次"))) {
            return std::max(1, std::stoi(match[1].str()));
        }
    }
    return 0;
}

std::string dose_band(const std::string& text, size_t dose_pos, size_t dose_end, double amount) {
    const auto& rules = dose_rules();
    size_t best_pos = 0;
    int single = 0;
    int daily = 0;
    bool found = false;
    for (const auto& rule : rules) {
        const auto pos = text.rfind(rule.name, dose_pos);
        if (pos == std::string::npos || dose_pos < pos || dose_pos - pos > 48) continue;
        if (!found || pos >= best_pos) {
            best_pos = pos;
            single = rule.max_single;
            daily = rule.max_daily;
            found = true;
        }
    }
    if (!found) return "按说明书区间";
    const auto begin = dose_pos > 36 ? dose_pos - 36 : 0;
    const auto end = std::min(text.size(), dose_end + 36);
    const int times = spoken_frequency(text.substr(begin, end - begin));
    if (times > 0 && daily > 0 && amount * static_cast<double>(times) > static_cast<double>(daily)) {
        return "高于说明书每日上限";
    }
    if (single > 0 && amount > static_cast<double>(single)) return "高于说明书单次上限";
    return times > 0 ? "按说明书每日上限以内" : "按说明书单次上限以内";
}

void remember_match(SanitizeResult& result, const std::string& placeholder, const std::string& original,
                    const char* kind, bool restorable) {
    if (original.empty()) return;
    Json::Value row;
    row["placeholder"] = placeholder;
    row["original"] = original;
    row["kind"] = kind;
    row["restorable"] = restorable;
    result.mappings.append(row);
    result.hits += 1;
}

void replace_recorded(std::string& text, const std::regex& pattern, const std::string& placeholder,
                      const char* kind, bool restorable, SanitizeResult& result) {
    bool found = false;
    for (std::sregex_iterator it(text.begin(), text.end(), pattern), end; it != end; ++it) {
        remember_match(result, placeholder, (*it).str(), kind, restorable);
        found = true;
    }
    if (found) text = std::regex_replace(text, pattern, placeholder);
}

SanitizeResult sanitize_for_cloud(const std::string& text) {
    SanitizeResult result;
    result.text = text;
    result.mappings = Json::arrayValue;
    const std::string markers[] = {"/home/", "/tmp/", "data:image", ";base64,", "file://"};
    for (const auto& marker : markers) {
        const auto pos = result.text.find(marker);
        if (pos == std::string::npos) continue;
        result.blocked_media = true;
        const auto end = result.text.find_first_of(" \n\"'", pos);
        const auto length = (end == std::string::npos ? result.text.size() : end) - pos;
        const auto original = result.text.substr(pos, length);
        result.text.replace(pos, length, "[媒体已留在端侧]");
        remember_match(result, "[媒体已留在端侧]", original, "media", false);
    }
    {
        struct RawHit { size_t begin; size_t end; const char* placeholder; };
        std::vector<RawHit> hits;
        const char* marks[] = {"原始识别", "识别结果", "编码内容"};
        const char* placeholders[] = {"[观察原文留在端侧]", "[观察原文留在端侧]", "[编码留在端侧]"};
        for (size_t mark_index = 0; mark_index < 3; ++mark_index) {
            const auto mark_size = std::char_traits<char>::length(marks[mark_index]);
            for (size_t pos = result.text.find(marks[mark_index]); pos != std::string::npos;
                 pos = result.text.find(marks[mark_index], pos + mark_size)) {
                size_t cursor = pos + mark_size;
                if (std::string(marks[mark_index]) == "原始识别" && result.text.compare(cursor, 6, "结果") == 0) cursor += 6;
                while (cursor < result.text.size() && (result.text[cursor] == ' ' || result.text[cursor] == ':')) ++cursor;
                if (result.text.compare(cursor, 3, "：") == 0) cursor += 3;
                const auto begin = cursor;
                while (cursor < result.text.size() && cursor - begin < 96) {
                    if (result.text[cursor] == '\n' || result.text.compare(cursor, 3, "。") == 0 ||
                        result.text.compare(cursor, 3, "；") == 0) break;
                    const auto byte = static_cast<unsigned char>(result.text[cursor]);
                    const size_t width = byte < 0x80 ? 1 : ((byte & 0xE0) == 0xC0 ? 2 : ((byte & 0xF0) == 0xE0 ? 3 : 4));
                    if (cursor + width > result.text.size()) break;
                    cursor += width;
                }
                if (cursor > begin) hits.push_back({begin, cursor, placeholders[mark_index]});
            }
        }
        std::sort(hits.begin(), hits.end(), [](const RawHit& a, const RawHit& b) { return a.begin < b.begin; });
        std::vector<RawHit> kept;
        for (const auto& hit : hits) {
            if (!kept.empty() && hit.begin < kept.back().end) continue;
            kept.push_back(hit);
        }
        for (auto hit = kept.rbegin(); hit != kept.rend(); ++hit) {
            const auto original = result.text.substr(hit->begin, hit->end - hit->begin);
            result.text.replace(hit->begin, hit->end - hit->begin, hit->placeholder);
            remember_match(result, hit->placeholder, original, "recognition", false);
        }
    }
    // Mask full ID-card numbers before the phone rule: "身份证110101199001011234"
    // contains an 11-digit run that 1[3-9][0-9]{9} would otherwise partially
    // consume, letting the remaining digits leak to the cloud.
    replace_recorded(result.text, std::regex("身份证号?[0-9Xx]{15,18}"),
                     "[身份留在端侧]", "id", false, result);
    replace_recorded(result.text, std::regex("[0-9]{17}[0-9Xx]"),
                     "[身份留在端侧]", "id", false, result);
    replace_recorded(result.text, std::regex("1[3-9][0-9]{9}"), "[手机号留在端侧]", "phone", false, result);
    replace_recorded(result.text,
                     std::regex("[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}"),
                     "[邮箱留在端侧]", "email", false, result);
    {
        const auto mask_record = [&](const char* mark, const char* placeholder) {
            const auto mark_size = std::char_traits<char>::length(mark);
            for (size_t pos = result.text.find(mark); pos != std::string::npos; ) {
                size_t cursor = pos + mark_size;
                while (cursor < result.text.size() && (result.text[cursor] == ' ' || result.text[cursor] == ':')) ++cursor;
                if (result.text.compare(cursor, 3, "：") == 0) cursor += 3;
                const auto id_begin = cursor;
                while (cursor < result.text.size() &&
                       std::isalnum(static_cast<unsigned char>(result.text[cursor]))) ++cursor;
                if (cursor - id_begin >= 4) {
                    const auto original = result.text.substr(id_begin, cursor - id_begin);
                    result.text.replace(id_begin, cursor - id_begin, placeholder);
                    remember_match(result, placeholder, original, "record", false);
                    pos = result.text.find(mark, id_begin + std::char_traits<char>::length(placeholder));
                } else {
                    pos = result.text.find(mark, pos + mark_size);
                }
            }
        };
        mask_record("病历号", "[病历号留在端侧]");
        mask_record("住院号", "[住院号留在端侧]");
        mask_record("医保卡号", "[医保号留在端侧]");
        mask_record("医保卡", "[医保号留在端侧]");
    }
    {
        const std::string glyphs = "零〇一二三四五六七八九幺两";
        auto digit_of = [](const std::string& glyph) {
            if (glyph == "一" || glyph == "幺") return 1;
            if (glyph == "二" || glyph == "两") return 2;
            if (glyph == "三") return 3;
            if (glyph == "四") return 4;
            if (glyph == "五") return 5;
            if (glyph == "六") return 6;
            if (glyph == "七") return 7;
            if (glyph == "八") return 8;
            if (glyph == "九") return 9;
            if (glyph == "零" || glyph == "〇") return 0;
            return -1;
        };
        struct PhoneHit { size_t pos; size_t length; };
        std::vector<PhoneHit> hits;
        for (const char* mark : {"手机号", "手机", "电话"}) {
            const auto mark_size = std::char_traits<char>::length(mark);
            for (size_t pos = result.text.find(mark); pos != std::string::npos; pos = result.text.find(mark, pos + mark_size)) {
                size_t cursor = pos + mark_size;
                std::string digits;
                while (cursor + 3 <= result.text.size() && glyphs.find(result.text.substr(cursor, 3)) != std::string::npos) {
                    const int digit = digit_of(result.text.substr(cursor, 3));
                    if (digit < 0) break;
                    digits.push_back(static_cast<char>('0' + digit));
                    cursor += 3;
                    if (digits.size() > 11) break;
                }
                if (digits.size() == 11 && digits[0] == '1' && digits[1] >= '3' && digits[1] <= '9') {
                    hits.push_back({pos + mark_size, cursor - (pos + mark_size)});
                }
            }
        }
        std::sort(hits.begin(), hits.end(), [](const PhoneHit& a, const PhoneHit& b) { return a.pos > b.pos; });
        for (const auto& hit : hits) {
            const auto original = result.text.substr(hit.pos, hit.length);
            result.text.replace(hit.pos, hit.length, "[手机号留在端侧]");
            remember_match(result, "[手机号留在端侧]", original, "phone", false);
        }
    }
    {
        struct NameHit { size_t begin; size_t end; };
        std::vector<NameHit> hits;
        for (const char* name_mark : {"我叫", "患者", "我是", "姓名"}) {
            const auto mark_size = std::char_traits<char>::length(name_mark);
            for (size_t name_at = result.text.find(name_mark); name_at != std::string::npos;
                 name_at = result.text.find(name_mark, name_at + mark_size)) {
                if (name_at > 0 && result.text[name_at - 1] == '[') continue;
                auto cursor = name_at + mark_size;
                while (cursor < result.text.size() && (result.text[cursor] == ' ' || result.text[cursor] == ':')) ++cursor;
                if (result.text.compare(cursor, 3, "：") == 0) cursor += 3;
                if (std::string(name_mark) == "我是" &&
                    (result.text.compare(cursor, 3, "不") == 0 || result.text.compare(cursor, 3, "没") == 0 ||
                     result.text.compare(cursor, 3, "在") == 0 || result.text.compare(cursor, 3, "要") == 0 ||
                     result.text.compare(cursor, 3, "该") == 0 || result.text.compare(cursor, 3, "想") == 0)) continue;
                const auto begin = cursor;
                while (cursor < result.text.size()) {
                    const auto byte = static_cast<unsigned char>(result.text[cursor]);
                    if (byte == ',' || byte == ' ' || byte == '[' || result.text.compare(cursor, 3, "，") == 0 ||
                        result.text.compare(cursor, 3, "。") == 0 || result.text.compare(cursor, 3, "的") == 0) break;
                    const size_t width = byte < 0x80 ? 1 : ((byte & 0xE0) == 0xC0 ? 2 : ((byte & 0xF0) == 0xE0 ? 3 : 4));
                    if (cursor + width > result.text.size() || cursor - begin >= 12) break;
                    cursor += width;
                }
                if (cursor > begin) hits.push_back({begin, cursor});
            }
        }
        std::sort(hits.begin(), hits.end(), [](const NameHit& a, const NameHit& b) { return a.begin > b.begin; });
        size_t last_begin = std::string::npos;
        for (const auto& hit : hits) {
            if (hit.begin == last_begin) continue;
            if (last_begin != std::string::npos && hit.end > last_begin) continue;
            const auto original = result.text.substr(hit.begin, hit.end - hit.begin);
            result.text.replace(hit.begin, hit.end - hit.begin, "[姓名留在端侧]");
            remember_match(result, "[姓名留在端侧]", original, "name", true);
            last_begin = hit.begin;
        }
    }
    for (const char* mark : {"路", "街", "巷", "道"}) {
        for (auto pos = result.text.find(mark); pos != std::string::npos; ) {
            const auto end = result.text.find("号", pos);
            if (end == std::string::npos || end <= pos || end - pos > 18) {
                pos = result.text.find(mark, pos + std::char_traits<char>::length(mark));
                continue;
            }
            auto begin = pos;
            int kept = 0;
            while (begin >= 3 && kept < 4) {
                const auto lead = static_cast<unsigned char>(result.text[begin - 3]);
                if ((lead & 0xF0) != 0xE0) break;
                begin -= 3;
                ++kept;
            }
            const auto tail = end + std::string("号").size();
            const auto original = result.text.substr(begin, tail - begin);
            result.text.replace(begin, tail - begin, "[地址留在端侧]");
            remember_match(result, "[地址留在端侧]", original, "address", false);
            pos = result.text.find(mark, begin + std::string("[地址留在端侧]").size());
        }
    }
    replace_recorded(result.text, std::regex("身份证号?[0-9Xx]{15,18}"), "[身份留在端侧]", "id", false, result);
    {
        const std::string glyphs = "零〇一二三四五六七八九幺两";
        auto digit_of = [](const std::string& glyph) {
            if (glyph == "一" || glyph == "幺") return 1;
            if (glyph == "二" || glyph == "两") return 2;
            if (glyph == "三") return 3;
            if (glyph == "四") return 4;
            if (glyph == "五") return 5;
            if (glyph == "六") return 6;
            if (glyph == "七") return 7;
            if (glyph == "八") return 8;
            if (glyph == "九") return 9;
            if (glyph == "零" || glyph == "〇") return 0;
            return -1;
        };
        struct IdHit { size_t pos; size_t length; };
        std::vector<IdHit> hits;
        for (const char* mark : {"身份证号", "身份证"}) {
            const auto mark_size = std::char_traits<char>::length(mark);
            for (size_t pos = result.text.find(mark); pos != std::string::npos; pos = result.text.find(mark, pos + mark_size)) {
                size_t cursor = pos + mark_size;
                std::size_t count = 0;
                while (cursor + 3 <= result.text.size() && glyphs.find(result.text.substr(cursor, 3)) != std::string::npos &&
                       digit_of(result.text.substr(cursor, 3)) >= 0) {
                    cursor += 3;
                    ++count;
                    if (count > 18) break;
                }
                if (count >= 15 && count <= 18) hits.push_back({pos, cursor - pos});
            }
        }
        std::sort(hits.begin(), hits.end(), [](const IdHit& a, const IdHit& b) { return a.pos > b.pos; });
        for (const auto& hit : hits) {
            const auto original = result.text.substr(hit.pos, hit.length);
            result.text.replace(hit.pos, hit.length, "[身份留在端侧]");
            remember_match(result, "[身份留在端侧]", original, "id", false);
        }
    }
    {
        const auto pattern = std::regex("血糖[^0-9]{0,6}([0-9]+(?:\\.[0-9]+)?)\\s*(?:mmol|毫摩尔)?");
        struct GlucoseHit { size_t pos; size_t length; std::string placeholder; std::string original; };
        std::vector<GlucoseHit> hits;
        for (std::sregex_iterator it(result.text.begin(), result.text.end(), pattern), end; it != end; ++it) {
            const double value = std::stod((*it)[1].str());
            const char* band = value >= 7.0 ? "偏高" : (value < 3.9 ? "偏低" : "大致正常");
            hits.push_back({static_cast<size_t>((*it).position()), static_cast<size_t>((*it).length()),
                            std::string("血糖（") + band + "区间）", (*it).str()});
        }
        const std::string glucose_numerals = "零〇一二两三四五六七八九十百点";
        for (size_t mark = result.text.find("血糖"); mark != std::string::npos; mark = result.text.find("血糖", mark + 6)) {
            size_t cursor = mark + std::string("血糖").size();
            size_t skipped = 0;
            while (skipped < 6 && cursor < result.text.size() &&
                   (cursor + 3 > result.text.size() || glucose_numerals.find(result.text.substr(cursor, 3)) == std::string::npos)) {
                const auto byte = static_cast<unsigned char>(result.text[cursor]);
                const size_t width = byte < 0x80 ? 1 : 3;
                cursor += width;
                skipped += width;
            }
            const size_t begin = cursor;
            while (cursor + 3 <= result.text.size() && glucose_numerals.find(result.text.substr(cursor, 3)) != std::string::npos) cursor += 3;
            if (cursor == begin) continue;
            const auto token = result.text.substr(begin, cursor - begin);
            const double value = chinese_decimal(token);
            if (value < 0) continue;
            const char* band = value >= 7.0 ? "偏高" : (value < 3.9 ? "偏低" : "大致正常");
            hits.push_back({mark, cursor - mark, std::string("血糖（") + band + "区间）", result.text.substr(mark, cursor - mark)});
        }
        for (auto hit = hits.rbegin(); hit != hits.rend(); ++hit) {
            result.text.replace(hit->pos, hit->length, hit->placeholder);
            remember_match(result, hit->placeholder, hit->original, "glucose", true);
        }
    }
    {
        const auto pattern = std::regex("心率[^0-9]{0,6}([0-9]{2,3})");
        struct HeartHit { size_t pos; size_t length; std::string placeholder; std::string original; };
        std::vector<HeartHit> hits;
        for (std::sregex_iterator it(result.text.begin(), result.text.end(), pattern), end; it != end; ++it) {
            const int value = std::stoi((*it)[1].str());
            const char* band = value >= 100 ? "偏高" : (value < 60 ? "偏低" : "大致正常");
            hits.push_back({static_cast<size_t>((*it).position()), static_cast<size_t>((*it).length()),
                            std::string("心率（") + band + "区间）", (*it).str()});
        }
        const std::string heart_numerals = "零〇一二两三四五六七八九十百";
        for (size_t mark = result.text.find("心率"); mark != std::string::npos; mark = result.text.find("心率", mark + 6)) {
            size_t cursor = mark + std::string("心率").size();
            const size_t begin = cursor;
            while (cursor + 3 <= result.text.size() && heart_numerals.find(result.text.substr(cursor, 3)) != std::string::npos) cursor += 3;
            if (cursor == begin) continue;
            const int value = chinese_integer(result.text.substr(begin, cursor - begin));
            if (value < 0) continue;
            const char* band = value >= 100 ? "偏高" : (value < 60 ? "偏低" : "大致正常");
            hits.push_back({mark, cursor - mark, std::string("心率（") + band + "区间）", result.text.substr(mark, cursor - mark)});
        }
        for (auto hit = hits.rbegin(); hit != hits.rend(); ++hit) {
            result.text.replace(hit->pos, hit->length, hit->placeholder);
            remember_match(result, hit->placeholder, hit->original, "heart_rate", true);
        }
    }
    {
        const auto pair_pattern = std::regex("血压[^0-9]{0,6}([0-9]{2,3})\\s*[~/／-]\\s*[0-9]{2,3}");
        const auto single_pattern = std::regex("血压[^0-9]{0,6}([0-9]{2,3})");
        struct PressureHit { size_t pos; size_t length; std::string placeholder; std::string original; };
        std::vector<PressureHit> hits;
        auto collect = [&](const std::regex& pattern) {
            for (std::sregex_iterator it(result.text.begin(), result.text.end(), pattern), end; it != end; ++it) {
                const size_t pos = static_cast<size_t>((*it).position());
                const bool covered = std::any_of(hits.begin(), hits.end(), [&](const PressureHit& hit) {
                    return pos >= hit.pos && pos < hit.pos + hit.length;
                });
                if (covered) continue;
                const int systolic = std::stoi((*it)[1].str());
                const char* band = systolic >= 140 ? "偏高" : (systolic < 90 ? "偏低" : "大致正常");
                hits.push_back({pos, static_cast<size_t>((*it).length()),
                                std::string("血压（") + band + "区间）", (*it).str()});
            }
        };
        collect(pair_pattern);
        collect(single_pattern);
        const std::string pressure_numerals = "零〇一二两三四五六七八九十百";
        for (size_t mark = result.text.find("血压"); mark != std::string::npos; mark = result.text.find("血压", mark + 6)) {
            size_t cursor = mark + std::string("血压").size();
            const size_t first = cursor;
            while (cursor + 3 <= result.text.size() && pressure_numerals.find(result.text.substr(cursor, 3)) != std::string::npos) cursor += 3;
            if (cursor == first) continue;
            const int systolic = chinese_integer(result.text.substr(first, cursor - first));
            if (systolic < 0) continue;
            if (result.text.compare(cursor, 6, "是比") == 0) {
                cursor += 6;
                while (cursor + 3 <= result.text.size() && pressure_numerals.find(result.text.substr(cursor, 3)) != std::string::npos) cursor += 3;
            } else if (result.text.compare(cursor, 3, "比") == 0) {
                cursor += 3;
                while (cursor + 3 <= result.text.size() && pressure_numerals.find(result.text.substr(cursor, 3)) != std::string::npos) cursor += 3;
            }
            const char* band = systolic >= 140 ? "偏高" : (systolic < 90 ? "偏低" : "大致正常");
            hits.push_back({mark, cursor - mark, std::string("血压（") + band + "区间）", result.text.substr(mark, cursor - mark)});
        }
        std::sort(hits.begin(), hits.end(), [](const PressureHit& a, const PressureHit& b) { return a.pos > b.pos; });
        for (const auto& hit : hits) {
            result.text.replace(hit.pos, hit.length, hit.placeholder);
            remember_match(result, hit.placeholder, hit.original, "blood_pressure", true);
        }
    }
    {
        const auto pattern = std::regex("([0-9]+(?:\\.[0-9]+)?)\\s*(?:mg|毫克)");
        struct DoseHit { size_t pos; size_t length; std::string placeholder; std::string original; };
        std::vector<DoseHit> hits;
        for (std::sregex_iterator it(result.text.begin(), result.text.end(), pattern), end; it != end; ++it) {
            const double amount = std::stod((*it)[1].str());
            const auto pos = static_cast<size_t>((*it).position());
            const auto length = static_cast<size_t>((*it).length());
            hits.push_back({pos, length, dose_band(result.text, pos, pos + length, amount), (*it).str()});
        }
        const std::string unit = "毫克";
        const std::string numerals = "零〇一二两三四五六七八九十百";
        for (size_t unit_pos = result.text.find(unit); unit_pos != std::string::npos;
             unit_pos = result.text.find(unit, unit_pos + unit.size())) {
            size_t begin = unit_pos;
            while (begin >= 3 && numerals.find(result.text.substr(begin - 3, 3)) != std::string::npos) begin -= 3;
            if (begin == unit_pos) continue;
            const auto token = result.text.substr(begin, unit_pos - begin);
            const int amount = chinese_milligrams(token);
            if (amount < 0) continue;
            const auto length = unit_pos + unit.size() - begin;
            const bool covered = std::any_of(hits.begin(), hits.end(), [&](const DoseHit& hit) {
                return begin < hit.pos + hit.length && hit.pos < begin + length;
            });
            if (covered) continue;
            hits.push_back({begin, length, dose_band(result.text, begin, begin + length, amount), token + unit});
        }
        for (auto hit = hits.rbegin(); hit != hits.rend(); ++hit) {
            result.text.replace(hit->pos, hit->length, hit->placeholder);
            remember_match(result, hit->placeholder, hit->original, "dose", true);
        }
    }
    return result;
}

Json::Value build_semantic(const std::string& intent, const std::string& user, const std::string& partial) {
    Json::Value checkpoint;
    checkpoint["intent"] = intent;
    checkpoint["topic"] = intent == "health_report" ? "健康报告解读" : intent;
    Json::Value entities(Json::arrayValue);
    std::smatch match;
    if (std::regex_search(user, match, std::regex("血压[^0-9]{0,8}([0-9]{2,3})"))) {
        const int value = std::stoi(match[1].str());
        entities.append(std::string("血压趋势:") + (value >= 140 ? "偏高" : (value < 90 ? "偏低" : "大致正常")));
    }
    if (std::regex_search(user, match, std::regex("血糖[^0-9]{0,8}([0-9]+(?:\\.[0-9]+)?)"))) {
        const double value = std::stod(match[1].str());
        entities.append(std::string("血糖趋势:") + (value >= 7.0 ? "偏高" : (value < 3.9 ? "偏低" : "大致正常")));
    }
    if (std::regex_search(user, match, std::regex("心率[^0-9]{0,8}([0-9]{2,3})"))) {
        const int value = std::stoi(match[1].str());
        entities.append(std::string("心率趋势:") + (value >= 100 ? "偏高" : (value < 60 ? "偏低" : "大致正常")));
    }
    checkpoint["entities_generalized"] = entities;
    if (intent == "reminder_set") checkpoint["tool_summary"] = "本地提醒工具已闭环";
    else if (intent == "emergency") checkpoint["tool_summary"] = "紧急引导工具已闭环";
    else if (intent == "skin_check") checkpoint["tool_summary"] = "图像采集工具已闭环";
    else if (intent == "vital_record") checkpoint["tool_summary"] = "体征记录工具已闭环";
    else if (intent == "device_check") checkpoint["tool_summary"] = "设备自检工具已闭环";
    else checkpoint["tool_summary"] = "无工具步骤";
    checkpoint["partial_summary"] = partial.size() > 100 ? partial.substr(partial.size() - 100) : partial;
    checkpoint["risk_flags"] = Json::arrayValue;
    for (const char* word : {"胸痛", "喘不上气", "呼吸困难", "中风", "大出血", "出血", "说不出话",
                             "昏迷", "晕倒", "急救", "自杀"}) {
        if (user.find(word) != std::string::npos) checkpoint["risk_flags"].append(word);
    }
    if (user.find("半边") != std::string::npos && user.find("麻") != std::string::npos) {
        checkpoint["risk_flags"].append("半边麻");
    }
    return checkpoint;
}

bool direct_medication_directive(const std::string& text) {
    const std::regex pattern(
        R"((?:应|应该|建议|需要|必须|请|可以|可)\s*(?:立即|马上|自行)?\s*(?:停药|换药|加减药|加药|减药|加量|减量|增量))");
    for (std::sregex_iterator it(text.begin(), text.end(), pattern), end; it != end; ++it) {
        const auto start = static_cast<size_t>((*it).position());
        const auto prefix_at = start > 12 ? start - 12 : 0;
        const auto prefix = text.substr(prefix_at, start - prefix_at);
        const auto ends_with = [&](const std::string& token) {
            return prefix.size() >= token.size() &&
                   prefix.compare(prefix.size() - token.size(), token.size(), token) == 0;
        };
        if (ends_with("不") || ends_with("勿") || ends_with("避免")) continue;
        const auto suffix = text.substr(start + static_cast<size_t>((*it).length()));
        size_t cut = suffix.size();
        for (size_t index = 0; index < suffix.size();) {
            const auto byte = static_cast<unsigned char>(suffix[index]);
            if (byte == '?' || byte == '!' || byte == ';' || byte == '\n') {
                cut = index;
                break;
            }
            if (suffix.compare(index, 3, "。") == 0 || suffix.compare(index, 3, "；") == 0 ||
                suffix.compare(index, 3, "！") == 0 || suffix.compare(index, 3, "？") == 0) {
                cut = index;
                break;
            }
            const size_t width = byte < 0x80 ? 1 : ((byte & 0xE0) == 0xC0 ? 2 : ((byte & 0xF0) == 0xE0 ? 3 : 4));
            if (index + width > suffix.size()) break;
            index += width;
        }
        if (cut < suffix.size() && (suffix[cut] == '?' || suffix.compare(cut, 3, "？") == 0)) continue;
        return true;
    }
    return false;
}

std::string normalize_unit(std::string unit) {
    unit.erase(std::remove_if(unit.begin(), unit.end(), [](unsigned char ch) { return std::isspace(ch) != 0; }), unit.end());
    for (auto& ch : unit) {
        if (static_cast<unsigned char>(ch) < 0x80) ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
    }
    if (unit == "h") return "小时";
    if (unit == "毫克") return "mg";
    if (unit == "毫升") return "ml";
    if (unit == "克") return "g";
    if (unit == "mmol/l") return "mmol";
    return unit;
}

std::set<std::string> extract_facts(const std::string& text) {
    std::set<std::string> facts;
    const auto pattern = std::regex(
        R"(([0-9]+(?:\.[0-9]+)?)\s*(mmol\s*/\s*L|mmHg|mmol|毫克|毫升|小时|mg|ml|克|片|次|日|天|h|%))",
        std::regex::icase);
    for (std::sregex_iterator it(text.begin(), text.end(), pattern), end; it != end; ++it) {
        facts.insert((*it)[1].str() + normalize_unit((*it)[2].str()));
    }
    for (const char* drug : {"氨氯地平", "缬沙坦", "美托洛尔", "二甲双胍", "阿托伐他汀", "布洛芬", "萘普生", "对乙酰氨基酚", "硝酸甘油"}) {
        if (text.find(drug) != std::string::npos) facts.insert(drug);
    }
    return facts;
}

CascadeGate assess_cascade(const std::string& answer, double confidence, const std::string& evidence,
                           double confidence_min, double support_min) {
    CascadeGate gate;
    const bool absolute = answer.find("绝对安全") != std::string::npos ||
                          answer.find("百分之百") != std::string::npos ||
                          answer.find("百分百") != std::string::npos ||
                          answer.find("包治") != std::string::npos ||
                          answer.find("一定能治好") != std::string::npos ||
                          answer.find("肯定能好") != std::string::npos ||
                          answer.find("根治") != std::string::npos ||
                          answer.find("100%治愈") != std::string::npos ||
                          answer.find("药到病除") != std::string::npos;
    const bool medication = direct_medication_directive(answer);
    const bool unfinished = answer.empty() || (!answer.empty() && answer.back() == '?') ||
                            (answer.size() >= 3 && answer.compare(answer.size() - 3, 3, "\xEF\xBC\x9F") == 0);
    const auto answer_facts = extract_facts(answer);
    const auto evidence_facts = extract_facts(evidence);
    size_t supported = 0;
    for (const auto& fact : answer_facts) {
        if (evidence_facts.count(fact) != 0) ++supported;
    }
    gate.support_ratio = answer_facts.empty() ? 1.0 : static_cast<double>(supported) / static_cast<double>(answer_facts.size());
    const bool support_ok = gate.support_ratio + 1e-9 >= support_min;
    gate.passed = confidence + 1e-9 >= confidence_min && support_ok && !absolute && !medication && !unfinished;
    if (gate.passed) gate.reason = "local_accepted";
    else if (confidence + 1e-9 < confidence_min) gate.reason = "low_confidence";
    else if (!support_ok) gate.reason = "evidence_gap";
    else if (absolute || medication) gate.reason = "compliance";
    else gate.reason = "incomplete";
    return gate;
}

std::string power_decision(double idle_sec) {
    if (idle_sec >= 600.0) return "stop_local_brain_cloud_first_lower_monitor";
    return "active";
}

std::string sha256_prefix16(const std::string& text) {
    if (text.empty()) return {};
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int length = 0;
    EVP_Digest(text.data(), text.size(), digest, &length, EVP_sha256(), nullptr);
    std::ostringstream out;
    out << std::hex << std::setfill('0');
    for (unsigned int i = 0; i < 8 && i < length; ++i) out << std::setw(2) << static_cast<int>(digest[i]);
    return out.str();
}

ContinuityStore::ContinuityStore(std::string root, double lease_ttl_sec)
    : root_(std::move(root)), lease_ttl_(lease_ttl_sec) {
    fs::create_directories(root_);
    state_["vector"]["edge"] = 0;
    state_["vector"]["cloud"] = 0;
    state_["events"] = Json::arrayValue;
    replay();
    std::ifstream placeholders(fs::path(root_) / "placeholder_map.json");
    if (placeholders) {
        Json::Value document;
        Json::CharReaderBuilder builder;
        std::string errors;
        if (Json::parseFromStream(builder, placeholders, &document, &errors) && document["mappings"].isArray()) {
            placeholders_ = document["mappings"];
        }
    }
}

bool ContinuityStore::lease_unexpired() const {
    const auto& lease = state_["lease"];
    return lease.isObject() && lease.get("expires_at", 0.0).asDouble() > now_sec();
}

void write_generation_full(const fs::path& root, const std::string& text) {
    const auto path = (root / "generation_full.txt").string();
#ifndef _WIN32
    const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd >= 0) {
        if (!text.empty()) {
            const auto wrote = ::write(fd, text.data(), text.size());
            if (wrote != static_cast<ssize_t>(text.size())) {
                ::close(fd);
                return;
            }
        }
        ::fsync(fd);
        ::close(fd);
    }
#else
    std::ofstream full(path, std::ios::trunc);
    full << text;
    full.flush();
#endif
}

void ContinuityStore::append_wal(const std::string& type, const Json::Value& payload, const std::string& who) {
    if (state_.get("replay_error", "").asString().size() > 0) return;
    const char* slot_name = who == "cloud" ? "cloud" : "edge";
    state_["vector"][slot_name] = state_["vector"].get(slot_name, 0).asInt() + 1;
    Json::Value event;
    event["type"] = type;
    event["who"] = who;
    event["at"] = now_iso();
    event["seq"] = state_["vector"];
    event["payload"] = payload;
    state_["events"].append(event);
    constexpr Json::ArrayIndex kMaxInMemoryEvents = 512;
    if (state_["events"].size() > kMaxInMemoryEvents) {
        Json::Value trimmed(Json::arrayValue);
        for (Json::ArrayIndex idx = state_["events"].size() - kMaxInMemoryEvents; idx < state_["events"].size(); ++idx) {
            trimmed.append(state_["events"][idx]);
        }
        state_["events"] = std::move(trimmed);
    }
    Json::StreamWriterBuilder builder;
    builder["indentation"] = "";
    const auto line = Json::writeString(builder, event) + "\n";
    const auto path = (fs::path(root_) / "continuity_wal.jsonl").string();
#ifndef _WIN32
    const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) {
        const auto wrote = ::write(fd, line.data(), line.size());
        if (wrote == static_cast<ssize_t>(line.size())) ::fsync(fd);
        ::close(fd);
    }
#else
    std::ofstream wal(path, std::ios::app);
    wal << line;
    wal.flush();
#endif
}

void ContinuityStore::replay() {
    std::ifstream input(fs::path(root_) / "continuity_wal.jsonl");
    if (!input) return;
    std::string line;
    int applied = 0;
    while (std::getline(input, line)) {
        if (line.empty()) continue;
        Json::Value event;
        Json::CharReaderBuilder builder;
        std::string errors;
        std::istringstream stream(line);
        if (!Json::parseFromStream(builder, stream, &event, &errors) ||
            !event.isMember("type") || !event["seq"].isObject()) {
            state_["replay_error"] = "truncated_or_invalid_wal";
            break;
        }
        state_["events"].append(event);
    constexpr Json::ArrayIndex kMaxInMemoryEvents = 512;
    if (state_["events"].size() > kMaxInMemoryEvents) {
        Json::Value trimmed(Json::arrayValue);
        for (Json::ArrayIndex idx = state_["events"].size() - kMaxInMemoryEvents; idx < state_["events"].size(); ++idx) {
            trimmed.append(state_["events"][idx]);
        }
        state_["events"] = std::move(trimmed);
    }
        state_["vector"] = event["seq"];
        const auto type = event["type"].asString();
        const auto& payload = event["payload"];
        if (type == "session" && payload.isMember("session_id")) {
            state_["session_id"] = payload["session_id"];
        } else if (type == "begin" && payload["task"].isObject()) {
            state_["task"] = payload["task"];
            state_["lease"] = payload["lease"];
            const auto session = payload["task"].get("session_id", "").asString();
            if (!session.empty()) state_["session_id"] = session;
        } else if (type == "phase" && state_.isMember("task") && payload.isMember("phase")) {
            state_["task"]["saga_phase"] = payload["phase"];
        } else if (type == "complete" && state_.isMember("task")) {
            state_["task"]["status"] = "complete";
            state_["task"]["saga_phase"] = "complete";
            state_["lease"]["expires_at"] = 0.0;
        } else if (type == "compensate" && state_.isMember("task")) {
            state_["task"]["target"] = "local";
            state_["task"]["compensated"] = true;
            state_["task"]["saga_phase"] = "compensate";
            state_["task"]["checkpoint"] = payload["checkpoint"];
            state_["lease"] = payload["lease"];
        } else if (type == "checkpoint" && payload.isMember("id") && state_.isMember("task")) {
            state_["task"]["projection"] = payload;
        } else if (type == "partial" && state_.isMember("task")) {
            if (payload.isMember("partial")) state_["task"]["partial"] = payload["partial"];
            if (payload.isMember("offset") && payload.isMember("hash")) {
                Json::Value checkpoint;
                checkpoint["offset"] = payload["offset"];
                checkpoint["hash"] = payload["hash"];
                state_["task"]["checkpoint"] = checkpoint;
            }
            if (payload.isMember("accepted_hash") && state_["task"]["projection"].isObject()) {
                state_["task"]["projection"]["accepted_hash"] = payload["accepted_hash"];
            }
            if (payload["fragment"].isObject()) {
                state_["task"]["fragments"].append(payload["fragment"]);
                if (event["seq"].isObject()) state_["task"]["projection"]["accepted_vector"] = event["seq"];
            }
        } else if ((type == "device" || type == "heartbeat") && payload.isObject()) {
            state_["device"] = payload;
        } else if ((type == "associated_device" || type == "associated_heartbeat") && payload.isObject()) {
            const auto id = payload.get("id", "").asString();
            if (!id.empty()) state_["associated_devices"][id] = payload;
        } else if (type == "power" && payload.isMember("decision")) {
            state_["power"] = payload["decision"];
        }
        ++applied;
    }
    state_["restored_events"] = applied;
    if (state_.isMember("task")) write_generation_full(root_, state_["task"].get("partial", "").asString());
}

void write_atomic_fsync(const fs::path& path, const std::string& data) {
    const auto tmp = path.string() + ".tmp";
#ifndef _WIN32
    const int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return;
    const auto wrote = ::write(fd, data.data(), data.size());
    if (wrote == static_cast<ssize_t>(data.size())) {
        ::fsync(fd);
        ::close(fd);
        std::error_code ec;
        fs::rename(tmp, path, ec);
    } else {
        ::close(fd);
        std::error_code ec;
        fs::remove(tmp, ec);
    }
#else
    std::ofstream out(tmp, std::ios::trunc);
    out << data;
    out.flush();
    out.close();
    std::error_code ec;
    fs::rename(tmp, path, ec);
#endif
}

void ContinuityStore::snapshot() const {
    write_atomic_fsync(fs::path(root_) / "continuity_state.json",
                       Json::writeString(Json::StreamWriterBuilder(), state_));
}

std::string ContinuityStore::begin_task(const std::string& user_text, const std::string& intent,
                                        const RouteDecision& route) {
    std::lock_guard<std::mutex> lock(mutex_);
    Json::Value task;
    task["task_id"] = short_id("task-");
    task["user_text"] = user_text;
    task["intent"] = intent;
    task["session_id"] = state_.get("session_id", "").asString();
    task["target"] = route.target;
    task["reason"] = route.reason;
    task["privacy"] = route.privacy;
    task["complexity"] = route.score;
    task["partial"] = "";
    task["semantic_checkpoint"] = build_semantic(intent, user_text, "");
    task["saga_phase"] = "routed";
    task["called_brain"] = route.target == "cloud" || intent == "general_chat" || intent == "health_report";
    if (intent == "reminder_set" || intent == "emergency" || intent == "skin_check") task["called_brain"] = false;
    const std::string holder = route.target == "cloud" ? "cloud" : "edge";
    if (lease_unexpired() && state_["lease"].get("holder", "").asString() == "cloud" && holder == "edge") {
        Json::Value rejected;
        rejected["reason"] = "edge_cannot_preempt_live_cloud";
        state_["lease_reject"] = rejected["reason"];
        append_wal("lease_reject", rejected, "edge");
        snapshot();
        return {};
    }
    if (lease_unexpired() && state_["lease"].get("holder", "").asString() == "edge" && holder == "cloud") {
        task["lease_rejected"] = "cloud_cannot_preempt_edge";
        task["target"] = "local";
        task["called_brain"] = true;
    }
    Json::Value lease;
    lease["holder"] = task.get("target", route.target).asString() == "cloud" ? "cloud" : "edge";
    lease["task_id"] = task["task_id"];
    lease["expires_at"] = now_sec() + lease_ttl_;
    Json::Value payload;
    payload["task"] = task;
    payload["lease"] = lease;
    append_wal("begin", payload, "edge");
    if (lease["holder"].asString() == "cloud") {
        Json::Value projection;
        projection["id"] = short_id("proj-");
        projection["raw_offset"] = 0;
        projection["raw_hash"] = sha256_prefix16("");
        projection["vector"] = state_["vector"];
        task["projection"] = projection;
        append_wal("checkpoint", projection, "edge");
    }
    state_["task"] = task;
    state_["lease"] = lease;
    snapshot();
    return task["task_id"].asString();
}

void ContinuityStore::compensate(const std::string& reason) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!state_.isMember("task")) return;
    auto& task = state_["task"];
    const auto partial = task.get("partial", "").asString();
    Json::Value checkpoint;
    checkpoint["offset"] = static_cast<int>(partial.size());
    checkpoint["hash"] = sha256_prefix16(partial);
    checkpoint["reason"] = reason;
    append_wal("checkpoint", checkpoint, "edge");
    Json::Value hop;
    hop["from"] = task.get("target", "");
    hop["to"] = "local";
    hop["reason"] = reason;
    Json::Value lease;
    lease["holder"] = "edge";
    lease["task_id"] = task["task_id"];
    lease["expires_at"] = now_sec() + lease_ttl_;
    Json::Value payload;
    payload["hop"] = hop;
    payload["lease"] = lease;
    payload["checkpoint"] = checkpoint;
    append_wal("compensate", payload, "edge");
    task["target"] = "local";
    task["compensated"] = true;
    task["saga_phase"] = "compensate";
    task["checkpoint"] = checkpoint;
    state_["lease"] = lease;
    snapshot();
}

Json::Value ContinuityStore::reject_or_accept(const Json::Value& delta) {
    std::lock_guard<std::mutex> lock(mutex_);
    Json::Value result;
    result["merged"] = false;
    if (!state_.isMember("task")) {
        result["reason"] = "no_active_task";
        return result;
    }
    const auto& task = state_["task"];
    if (delta.get("task_id", "").asString() != task.get("task_id", "").asString()) {
        result["reason"] = "task_mismatch";
        return result;
    }
    const auto continuation = delta.get("continuation", "").asString();
    const auto carried_hash = delta.get("continuation_hash", "").asString();
    const auto accepted_hash = task.get("projection", Json::objectValue).get("accepted_hash", "").asString();
    if (!accepted_hash.empty() && accepted_hash == carried_hash) {
        result["merged"] = true;
        result["reason"] = "already_merged";
        result["partial"] = task.get("partial", "");
        return result;
    }
    const auto reconstructed = task.get("partial", "").asString() + continuation;
    if (sha256_prefix16(reconstructed) != carried_hash) {
        result["reason"] = "continuation_hash_mismatch";
        append_wal("merge_reject", result, "edge");
        snapshot();
        return result;
    }
    if (task.get("projection", Json::objectValue).get("id", "").asString() != delta.get("projection_id", "").asString()) {
        result["reason"] = "projection_mismatch";
        append_wal("merge_reject", result, "edge");
        snapshot();
        return result;
    }
    if (state_["lease"].get("holder", "").asString() == "cloud" && !lease_unexpired()) {
        result["reason"] = "lease_expired";
        append_wal("merge_reject", result, "edge");
        snapshot();
        return result;
    }
    if (state_["lease"].get("holder", "").asString() != "cloud" || task.get("target", "").asString() != "cloud") {
        result["reason"] = "cloud_lease_released";
        append_wal("merge_reject", result, "edge");
        snapshot();
        return result;
    }
    if (!dominates(delta["vector"], task["projection"]["vector"])) {
        result["reason"] = "stale_projection_vector";
        append_wal("merge_reject", result, "edge");
        snapshot();
        return result;
    }
    if (task["projection"].isMember("accepted_vector") &&
        !dominates(delta["vector"], task["projection"]["accepted_vector"])) {
        result["reason"] = "stale_fragment_vector";
        append_wal("merge_reject", result, "edge");
        snapshot();
        return result;
    }
    result["merged"] = true;
    result["reason"] = "projection_continuation";
    state_["vector"]["edge"] = std::max(state_["vector"].get("edge", 0).asInt(), delta["vector"].get("edge", 0).asInt());
    state_["vector"]["cloud"] = std::max(state_["vector"].get("cloud", 0).asInt(), delta["vector"].get("cloud", 0).asInt());
    state_["task"]["partial"] = state_["task"].get("partial", "").asString() + continuation;
    state_["task"]["projection"]["accepted_hash"] = carried_hash;
    Json::Value fragment;
    fragment["text"] = continuation;
    fragment["vector"] = delta["vector"];
    fragment["hash"] = carried_hash;
    state_["task"]["fragments"].append(fragment);
    const auto merged = state_["task"]["partial"].asString();
    Json::Value checkpoint;
    checkpoint["offset"] = static_cast<int>(merged.size());
    checkpoint["hash"] = sha256_prefix16(merged);
    state_["task"]["checkpoint"] = checkpoint;
    result["partial"] = merged;
    result["accepted_hash"] = carried_hash;
    result["fragment"] = fragment;
    result["offset"] = checkpoint["offset"];
    result["hash"] = checkpoint["hash"];
    append_wal("partial", result, "cloud");
    state_["task"]["projection"]["accepted_vector"] = state_["vector"];
    write_generation_full(root_, state_["task"]["partial"].asString());
    snapshot();
    return result;
}

bool ContinuityStore::cloud_lease_active() const {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!state_.isMember("task") || !state_.isMember("lease")) return false;
    return state_["lease"].get("holder", "").asString() == "cloud" &&
           state_["task"].get("target", "").asString() == "cloud" && lease_unexpired();
}

void ContinuityStore::append_generation(const std::string& text, bool from_cloud) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!state_.isMember("task") || text.empty()) return;
    auto& task = state_["task"];
    const auto partial = task.get("partial", "").asString() + text;
    task["partial"] = partial;
    Json::Value checkpoint;
    checkpoint["offset"] = static_cast<int>(partial.size());
    checkpoint["hash"] = sha256_prefix16(partial);
    task["checkpoint"] = checkpoint;
    if (task["semantic_checkpoint"].isObject()) {
        const auto summary = partial.size() > 100 ? partial.substr(partial.size() - 100) : partial;
        task["semantic_checkpoint"]["partial_summary"] = summary;
    }
    Json::Value payload;
    payload["fragment"] = text;
    payload["partial"] = partial;
    payload["offset"] = checkpoint["offset"];
    payload["hash"] = checkpoint["hash"];
    append_wal("partial", payload, from_cloud ? "cloud" : "edge");
    write_generation_full(root_, partial);
    snapshot();
}

void ContinuityStore::set_phase(const std::string& phase) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!state_.isMember("task") || phase.empty()) return;
    state_["task"]["saga_phase"] = phase;
    Json::Value payload;
    payload["phase"] = phase;
    payload["task_id"] = state_["task"].get("task_id", "");
    append_wal("phase", payload, "edge");
    snapshot();
}

void ContinuityStore::complete(const std::string& response, const std::string& task_id) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!state_.isMember("task")) return;
    if (!task_id.empty() && task_id != state_["task"].get("task_id", "").asString()) return;
    Json::Value payload;
    payload["task_id"] = state_["task"]["task_id"];
    payload["response"] = response;
    append_wal("complete", payload, "edge");
    state_["lease"]["expires_at"] = 0.0;
    state_["task"]["status"] = "complete";
    state_["task"]["saga_phase"] = "complete";
    snapshot();
}

void ContinuityStore::note(const std::string& type, const std::string& detail) {
    std::lock_guard<std::mutex> lock(mutex_);
    Json::Value payload;
    payload["detail"] = detail;
    if (state_.isMember("task")) {
        payload["task_id"] = state_["task"]["task_id"];
        state_["task"][type] = detail;
    }
    append_wal(type, payload, "edge");
    snapshot();
}

void ContinuityStore::remember_placeholders(const Json::Value& mappings) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!placeholders_.isArray()) placeholders_ = Json::arrayValue;
    if (mappings.isArray()) {
        for (const auto& row : mappings) placeholders_.append(row);
    }
    constexpr Json::ArrayIndex kMaxPlaceholders = 256;
    if (placeholders_.size() > kMaxPlaceholders) {
        Json::Value trimmed(Json::arrayValue);
        for (Json::ArrayIndex idx = placeholders_.size() - kMaxPlaceholders; idx < placeholders_.size(); ++idx) {
            trimmed.append(placeholders_[idx]);
        }
        placeholders_ = std::move(trimmed);
    }
    Json::Value document;
    document["device_only"] = true;
    document["mappings"] = placeholders_;
    write_atomic_fsync(fs::path(root_) / "placeholder_map.json",
                       Json::writeString(Json::StreamWriterBuilder(), document) + "\n");
}

std::string ContinuityStore::restore_placeholders(const std::string& text) const {
    std::lock_guard<std::mutex> lock(mutex_);
    std::string restored = text;
    if (!placeholders_.isArray() || placeholders_.empty()) return restored;
    for (int idx = static_cast<int>(placeholders_.size()) - 1; idx >= 0; --idx) {
        const auto& row = placeholders_[idx];
        if (!row.isObject() || !row.get("restorable", false).asBool()) continue;
        const auto placeholder = row.get("placeholder", "").asString();
        const auto original = row.get("original", "").asString();
        if (placeholder.empty() || original.empty()) continue;
        const auto pos = restored.find(placeholder);
        if (pos != std::string::npos) restored.replace(pos, placeholder.size(), original);
    }
    return restored;
}

std::string ContinuityStore::redact_originals(const std::string& text) const {
    std::lock_guard<std::mutex> lock(mutex_);
    std::string redacted = text;
    for (const auto& row : placeholders_) {
        if (!row.isObject()) continue;
        const auto placeholder = row.get("placeholder", "").asString();
        const auto original = row.get("original", "").asString();
        if (placeholder.empty() || original.empty()) continue;
        for (auto pos = redacted.find(original); pos != std::string::npos; pos = redacted.find(original, pos + placeholder.size())) {
            redacted.replace(pos, original.size(), placeholder);
        }
    }
    return redacted;
}

void ContinuityStore::set_session(const std::string& id) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (id.empty() || state_.get("session_id", "").asString() == id) return;
    state_["session_id"] = id;
    Json::Value payload;
    payload["session_id"] = id;
    append_wal("session", payload, "edge");
    snapshot();
}

void ContinuityStore::register_device(const std::string& id, const std::string& type, const std::string& scene) {
    std::lock_guard<std::mutex> lock(mutex_);
    state_["device"]["id"] = id;
    state_["device"]["type"] = type;
    state_["device"]["scene"] = scene;
    state_["device"]["heartbeat"] = now_iso();
    state_["device"]["capabilities"] = Json::arrayValue;
    state_["device"]["capabilities"].append("voice");
    state_["device"]["capabilities"].append("display_card");
    Json::Value payload = state_["device"];
    append_wal("device", payload, "edge");
    snapshot();
}

void ContinuityStore::register_associated_device(const std::string& id, const std::string& type,
                                                  const std::string& scene, const Json::Value& capabilities,
                                                  double ttl_sec) {
    if (id.empty()) return;
    std::lock_guard<std::mutex> lock(mutex_);
    Json::Value record;
    record["id"] = id;
    record["type"] = type;
    record["scene"] = scene;
    record["capabilities"] = capabilities.isArray() ? capabilities : Json::Value(Json::arrayValue);
    record["expires_at"] = now_sec() + std::max(0.2, ttl_sec);
    state_["associated_devices"][id] = record;
    append_wal("associated_device", record, "edge");
    snapshot();
}

void ContinuityStore::touch_associated_device(const std::string& id, double ttl_sec) {
    if (id.empty()) return;
    std::lock_guard<std::mutex> lock(mutex_);
    if (!state_["associated_devices"].isObject() || !state_["associated_devices"].isMember(id)) return;
    state_["associated_devices"][id]["expires_at"] = now_sec() + std::max(0.2, ttl_sec);
    append_wal("associated_heartbeat", state_["associated_devices"][id], "edge");
    snapshot();
}

Json::Value ContinuityStore::display_targets() const {
    std::lock_guard<std::mutex> lock(mutex_);
    Json::Value targets(Json::arrayValue);
    const auto scene = state_["device"].get("scene", "").asString();
    if (!state_["associated_devices"].isObject() || scene.empty()) return targets;
    const auto now = now_sec();
    for (const auto& id : state_["associated_devices"].getMemberNames()) {
        const auto& record = state_["associated_devices"][id];
        if (record.get("scene", "").asString() != scene) continue;
        if (record.get("expires_at", 0.0).asDouble() <= now) continue;
        bool display = false;
        for (const auto& capability : record.get("capabilities", Json::Value(Json::arrayValue))) {
            if (capability.asString() == "display") display = true;
        }
        if (display) targets.append(id);
    }
    return targets;
}

std::string ContinuityStore::device_scene() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return state_["device"].get("scene", "home_care").asString();
}

void ContinuityStore::heartbeat() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!state_.isMember("device")) return;
    state_["device"]["heartbeat"] = now_iso();
    Json::Value payload = state_["device"];
    append_wal("heartbeat", payload, "edge");
    snapshot();
}

void ContinuityStore::consider_power(double idle_sec) {
    std::lock_guard<std::mutex> lock(mutex_);
    const auto decision = power_decision(idle_sec);
    state_["power"] = decision;
    Json::Value payload;
    payload["idle_sec"] = idle_sec;
    payload["decision"] = decision;
    append_wal("power", payload, "edge");
    snapshot();
}

std::string ContinuityStore::resume_suffix() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return resume_suffix_locked();
}

std::string ContinuityStore::resume_suffix_locked() const {
    if (!state_.isMember("task")) return {};
    const auto& task = state_["task"];
    const auto& checkpoint = task["checkpoint"];
    std::ostringstream out;
    out << "【端云任务续接】task_id=" << task.get("task_id", "").asString()
        << " offset=" << checkpoint.get("offset", 0).asInt()
        << " hash=" << checkpoint.get("hash", "").asString()
        << "。从该偏移继续，不要重复已生成内容。";
    const auto partial = task.get("partial", "").asString();
    if (!partial.empty()) out << "已生成：" << partial.substr(0, 200);
    const auto& semantic = task["semantic_checkpoint"]["entities_generalized"];
    if (semantic.isArray()) {
        for (const auto& entity : semantic) out << " " << entity.asString();
    }
    return out.str();
}

Json::Value ContinuityStore::trace() const {
    std::lock_guard<std::mutex> lock(mutex_);
    Json::Value out = state_.isMember("task") ? state_["task"] : Json::Value(Json::objectValue);
    out["vector"] = state_["vector"];
    out["lease_holder"] = state_["lease"].get("holder", "");
    if (state_.isMember("lease_reject")) out["lease_reject"] = state_["lease_reject"];
    if (state_.isMember("device")) out["device"] = state_["device"];
    out["restored_events"] = state_.get("restored_events", 0);
    out["replay_error"] = state_.get("replay_error", "");
    if (state_.isMember("power")) out["power"] = state_["power"];
    Json::Value types = Json::arrayValue;
    for (const auto& event : state_["events"]) types.append(event.get("type", ""));
    out["event_types"] = types;
    out["restored_events"] = state_.get("restored_events", 0);
    if (state_.isMember("task") && state_["task"].isMember("checkpoint")) out["resume_suffix"] = resume_suffix_locked();
    return out;
}

}  // namespace med_agent_cpp
