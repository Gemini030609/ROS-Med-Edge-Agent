#include "med_agent_cpp/asr/barge_in_policy.h"
#include <cassert>

int main() {
    using med_agent_cpp::is_meaningful_barge_in;
    assert(!is_meaningful_barge_in("嗯嗯", "请多喝水。"));
    assert(!is_meaningful_barge_in("请 多 喝 水", "请多喝水。"));
    assert(!is_meaningful_barge_in("", "请多喝水。"));
    assert(!is_meaningful_barge_in("今天", "请多喝水。"));
    assert(!is_meaningful_barge_in("你好", "请多喝水。"));
    assert(is_meaningful_barge_in("提醒我喝水", "请多喝水。"));
    assert(is_meaningful_barge_in("停止", "请多喝水。"));
    assert(is_meaningful_barge_in("为什么", "请多喝水。"));
    assert(is_meaningful_barge_in("嗯", "需要我继续吗？"));
}
