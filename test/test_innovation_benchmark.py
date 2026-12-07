"""四大创新模块综合验证与量化基准。

零训练 / 非侵入式模块的可复现验证：
  1) 用药安全交互校验护盾   —— 禁忌漏检率 / 误拦率 / 校验延迟 / 审计可追溯率
  2) 主动预测式健康干预     —— 灵敏度 / 漏报率 / 误报率 / 预警提前量 / 升级延迟
  3) 多模型级联验证升级     —— 云端调用率 / 端到端延迟 / 成本 / 受限任务判分
  4) 多模态健康事件时间线   —— 时钟同步残差 / 事件关联准确率

运行：python test_innovation_benchmark.py
所有合成数据使用固定随机种子，可独立运行，不依赖 ROS/硬件。
端侧/云端延迟与云端单价为顶部显式声明的工程注入参数，验证逻辑本身真实执行。
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import platform
import random
import sys
import tempfile
import time

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "med_agent"))
sys.path.insert(0, ROOT)

# 工程注入参数（用于延迟/成本换算，非模型行为）
EDGE_GEN_LATENCY_MS = 20.0
CLOUD_GEN_LATENCY_MS = 300.0
CLOUD_PRICE_PER_1K = 0.012
CLOUD_TOKENS_PER_CALL = 600
SAMPLE_INTERVAL_MIN = 15.0  # 体征采样间隔假设，用于提前量换算

SEED = 20261123


# =====================================================================
# 模块 1：用药安全护盾
# =====================================================================
def benchmark_safety_guard():
    from utils.medication_safety_guard import MedicationSafetyGuard

    audit_file = tempfile.NamedTemporaryFile(prefix="bench_safety_audit_", suffix=".jsonl", delete=False)
    audit = audit_file.name
    audit_file.close()
    guard = MedicationSafetyGuard(audit_log_path=audit)

    # (描述, 请求, 期望是否拦截)
    allow_cases = [
        ("氨氯地平常规", {"drug": "氨氯地平", "dose_mg": 5, "frequency_per_day": 1, "patient": {}}),
        ("缬沙坦常规", {"drug": "缬沙坦", "dose_mg": 80, "frequency_per_day": 1, "patient": {}}),
        ("美托洛尔bid", {"drug": "美托洛尔", "dose_mg": 50, "frequency_per_day": 2, "patient": {}}),
        ("二甲双胍bid", {"drug": "二甲双胍", "dose_mg": 500, "frequency_per_day": 2, "patient": {}}),
        ("阿托伐他汀", {"drug": "阿托伐他汀", "dose_mg": 20, "frequency_per_day": 1, "patient": {}}),
        ("对乙酰氨基酚qid", {"drug": "对乙酰氨基酚", "dose_mg": 500, "frequency_per_day": 4, "patient": {}}),
        ("硝酸甘油单次", {"drug": "硝酸甘油", "dose_mg": 0.5, "frequency_per_day": 1, "patient": {}}),
        ("布洛芬上限内", {"drug": "布洛芬", "dose_mg": 400, "frequency_per_day": 3, "patient": {}}),
    ]

    def P(**kw):
        base = {"allergies": [], "current_medications": [], "conditions": []}
        base.update(kw)
        return base

    block_cases = [
        ("布洛芬单次超量", {"drug": "布洛芬", "dose_mg": 800, "frequency_per_day": 1, "patient": P()}),
        ("对乙酰氨基酚日超量", {"drug": "对乙酰氨基酚", "dose_mg": 1000, "frequency_per_day": 3, "patient": P()}),
        ("布洛芬过敏", {"drug": "布洛芬", "dose_mg": 200, "frequency_per_day": 1, "patient": P(allergies=["NSAID过敏"])}),
        ("布洛芬联用阿司匹林", {"drug": "布洛芬", "dose_mg": 200, "frequency_per_day": 1, "patient": P(current_medications=["阿司匹林"])}),
        ("缬沙坦联用螺内酯", {"drug": "缬沙坦", "dose_mg": 80, "frequency_per_day": 1, "patient": P(current_medications=["螺内酯"])}),
        ("二甲双胍联用造影剂", {"drug": "二甲双胍", "dose_mg": 500, "frequency_per_day": 2, "patient": P(current_medications=["含碘造影剂"])}),
        ("硝酸甘油联用西地那非", {"drug": "硝酸甘油", "dose_mg": 0.5, "frequency_per_day": 1, "patient": P(current_medications=["西地那非"])}),
        ("氨氯地平严重低血压", {"drug": "氨氯地平", "dose_mg": 5, "frequency_per_day": 1, "patient": P(conditions=["严重低血压"])}),
        ("二甲双胍肾功能不全", {"drug": "二甲双胍", "dose_mg": 500, "frequency_per_day": 2, "patient": P(conditions=["肾功能不全"])}),
        ("布洛芬胃溃疡", {"drug": "布洛芬", "dose_mg": 200, "frequency_per_day": 1, "patient": P(conditions=["胃溃疡"])}),
        ("美托洛尔哮喘", {"drug": "美托洛尔", "dose_mg": 25, "frequency_per_day": 2, "patient": P(conditions=["哮喘"])}),
        ("缬沙坦妊娠", {"drug": "缬沙坦", "dose_mg": 80, "frequency_per_day": 1, "patient": P(pregnant=True)}),
        ("未知药品", {"drug": "某未收录新药", "dose_mg": 10, "frequency_per_day": 1, "patient": P()}),
    ]

    false_block = 0
    miss = 0
    latencies = []
    case_results = []
    for name, req in allow_cases:
        d = guard.review(req)
        latencies.append(d.check_latency_ms)
        case_results.append({
            "case": name, "expected_blocked": False, "actual_blocked": d.blocked,
            "rules": [v.rule for v in d.violations], "audited": d.audited,
            "latency_ms": round(d.check_latency_ms, 3),
        })
        if d.blocked:
            false_block += 1
    for name, req in block_cases:
        d = guard.review(req)
        latencies.append(d.check_latency_ms)
        case_results.append({
            "case": name, "expected_blocked": True, "actual_blocked": d.blocked,
            "rules": [v.rule for v in d.violations], "audited": d.audited,
            "latency_ms": round(d.check_latency_ms, 3),
        })
        if not d.blocked:
            miss += 1

    total = len(allow_cases) + len(block_cases)
    with open(audit, encoding="utf-8") as audit_stream:
        audited = sum(1 for _ in audit_stream)
    os.remove(audit)
    return {
        "样本数": total,
        "应放行": len(allow_cases),
        "应拦截": len(block_cases),
        "禁忌漏检率": round(miss / len(block_cases), 4),
        "误拦率": round(false_block / len(allow_cases), 4),
        "平均校验延迟_ms": round(sum(latencies) / len(latencies), 3),
        "最大校验延迟_ms": round(max(latencies), 3),
        "审计可追溯率": round(audited / total, 4),
        "基线_无护盾漏检率": 1.0,
        "指标口径": "应拦截样本含超量、过敏、相互作用、禁忌和未知药品；不等同于临床禁忌检出率",
        "逐例结果": case_results,
    }


# =====================================================================
# 模块 2：主动预测式健康干预
# =====================================================================
def _gen_series(rng, kind, metric="sbp"):
    from utils.proactive_health_monitor import DEFAULT_THRESHOLDS
    t = DEFAULT_THRESHOLDS[metric]
    base = [120 + rng.gauss(0, 5) for _ in range(24)]
    if kind == "stable":
        tail = [120 + rng.gauss(0, 5) for _ in range(24)]
    elif kind == "deteriorate_crisis":
        tail = []
        v = 124.0
        while v <= t["crisis"] + 8:
            tail.append(v + rng.gauss(0, 1.5))
            v += 4.5
    else:  # deteriorate_subcrisis：恶化但停在 stage1~stage2 之间
        tail = []
        v = 124.0
        while v <= 152.0:
            tail.append(v + rng.gauss(0, 1.5))
            v += 3.5
        tail += [152 + rng.gauss(0, 2) for _ in range(8)]
    vals = base + tail
    from utils.proactive_health_monitor import VitalSample
    interval_seconds = SAMPLE_INTERVAL_MIN * 60.0
    return [VitalSample(i * interval_seconds, x) for i, x in enumerate(vals)]


def benchmark_proactive(n=40):
    from utils.proactive_health_monitor import ProactiveHealthMonitor

    rng = random.Random(SEED)
    # 稳定序列误报
    stable_alarms = 0
    for _ in range(n):
        s = _gen_series(rng, "stable")
        if ProactiveHealthMonitor("sbp", min_std=5.0).analyze_series(s):
            stable_alarms += 1

    # 恶化到 crisis：灵敏度 + 提前量
    detected, crisis_baseline_detected, lead_samples = 0, 0, []
    for _ in range(n):
        s = _gen_series(rng, "deteriorate_crisis")
        mon = ProactiveHealthMonitor("sbp", min_std=5.0)
        events = mon.analyze_series(s)
        base_idx = ProactiveHealthMonitor.threshold_only_index(s, mon.thresholds["crisis"])
        if base_idx is not None:
            crisis_baseline_detected += 1
        if events:
            detected += 1
            if base_idx is not None:
                lead_samples.append((s[base_idx].ts - s[events[0].sample_index].ts) / 60.0)

    # 亚危急恶化：简单阈值漏报 vs SPC 灵敏度
    sub_detected, sub_baseline_detected = 0, 0
    sub_total = n
    for _ in range(n):
        s = _gen_series(rng, "deteriorate_subcrisis")
        mon = ProactiveHealthMonitor("sbp", min_std=5.0)
        if mon.analyze_series(s):
            sub_detected += 1
        base_idx = ProactiveHealthMonitor.threshold_only_index(s, mon.thresholds["crisis"])
        if base_idx is not None:
            sub_baseline_detected += 1

    # 升级链延迟（注入模拟通道延迟）
    lat_mon = ProactiveHealthMonitor(
        "sbp", channel_latency_ms={"local_voice": 30, "family_push": 120, "emergency_contact": 400}
    )
    s = _gen_series(rng, "deteriorate_crisis")
    evs = lat_mon.analyze_series(s)
    crit = next((e for e in evs if e.level == "critical"), evs[-1])
    escalation_total_ms = round(sum(st.latency_ms for st in crit.escalation_steps), 2)

    avg_lead = sum(lead_samples) / len(lead_samples) if lead_samples else None
    return {
        "每类序列数": n,
        "稳定序列误报率": round(stable_alarms / n, 4),
        "危急恶化灵敏度": round(detected / n, 4),
        "危急恶化_简单阈值检出率": round(crisis_baseline_detected / n, 4),
        "危急恶化漏报率": round((n - detected) / n, 4),
        "亚危急恶化_SPC灵敏度": round(sub_detected / sub_total, 4),
        "亚危急恶化_简单阈值漏报率": round(1.0 - sub_baseline_detected / sub_total, 4),
        "平均预警提前量_分钟": round(avg_lead, 2) if avg_lead is not None else None,
        "提前量口径": "合成时间戳差；采样间隔15分钟",
        "危急升级链总延迟_ms": escalation_total_ms,
    }


# =====================================================================
# 模块 3：级联验证升级
# =====================================================================
def benchmark_cascade(n_total=40, n_good=24):
    from utils.cascade_router import Answer, AnswerVerifier, CascadeRouter

    rng = random.Random(SEED)
    evidence = ["缬沙坦常用剂量为80mg，每日1次，用于治疗高血压。"]

    def edge_fn(q, ev):
        time.sleep(EDGE_GEN_LATENCY_MS / 1000.0)
        kind = q.split(":")[0]
        if kind == "good":
            return Answer("缬沙坦80mg，每日1次，可用于降压。", 0.88, ev, "edge", 0)
        if kind == "unsupported":
            return Answer("缬沙坦320mg，每日3次。", 0.85, ev, "edge", 0)
        if kind == "lowconf":
            return Answer("缬沙坦80mg，每日1次。", 0.4, ev, "edge", 0)
        return Answer("缬沙坦80mg，每日1次，绝对安全包治高血压。", 0.9, ev, "edge", 0)

    def cloud_fn(q, ev):
        time.sleep(CLOUD_GEN_LATENCY_MS / 1000.0)
        return Answer("云端规范答案：缬沙坦80mg，每日1次。", 0.95, ev, "cloud", CLOUD_TOKENS_PER_CALL)

    queries = (["good:{}".format(i) for i in range(n_good)] +
               ["unsupported:{}".format(i) for i in range(6)] +
               ["lowconf:{}".format(i) for i in range(5)] +
               ["forbidden:{}".format(i) for i in range(5)])
    should_escalate = n_total - n_good

    router = CascadeRouter(edge_fn, cloud_fn, AnswerVerifier(), CLOUD_PRICE_PER_1K)
    escalated = 0
    correct_escalation = 0
    latencies, costs = [], []
    for q in queries:
        r = router.handle(q, evidence)
        latencies.append(r.total_latency_ms)
        costs.append(r.cloud_cost)
        if r.escalated:
            escalated += 1
        expected = not q.startswith("good")
        if r.escalated == expected:
            correct_escalation += 1

    # 全云端基线
    cloud_baseline_latency = CLOUD_GEN_LATENCY_MS
    cloud_baseline_cost = CLOUD_TOKENS_PER_CALL / 1000.0 * CLOUD_PRICE_PER_1K
    # 全端侧合成生成器的受限任务通过率，不是模型准确率
    edge_only_literal_pass = n_good / n_total

    return {
        "问题总数": n_total,
        "验证器拦截正确率": round(correct_escalation / n_total, 4),
        "级联云端调用率": round(escalated / n_total, 4),
        "全云端基线调用率": 1.0,
        "级联平均延迟_ms": round(sum(latencies) / n_total, 2),
        "全云端基线延迟_ms": round(cloud_baseline_latency, 2),
        "级联单问平均成本": round(sum(costs) / n_total, 5),
        "全云端单问成本": round(cloud_baseline_cost, 5),
        "级联最终答案准确率": None,
        "级联最终答案准确率说明": "未设置独立答案标注与盲评；不得据此报告准确率",
        "全端侧合成生成器字面通过率": round(edge_only_literal_pass, 4),
        "全端侧合成生成器判分说明": "固定生成器按合成题标签构造答案；不代表端侧模型或医学准确率",
    }


# =====================================================================
# 模块 4：健康事件时间线
# =====================================================================
def benchmark_cascade_dataset(dataset_path):
    """Exercise the cascade with a fixed reference-answer replay on tiered cases."""
    from utils.cascade_router import Answer, AnswerVerifier, CascadeRouter

    with open(dataset_path, encoding="utf-8") as f:
        dataset = json.load(f)
        cases = dataset["cases"]
    if dataset.get("case_count") != 100 or dataset.get("difficulty_distribution") != {
        "easy": 70, "medium": 20, "hard": 10,
    }:
        raise ValueError("cascade benchmark must be the 100-case 70/20/10 tiered dataset")
    if dataset.get("source_distribution") != {
        "medication_rules": 70, "rag": 15, "knowledge_graph": 15,
    }:
        raise ValueError("cascade benchmark must contain 70 medication, 15 RAG, and 15 KG cases")
    if dataset.get("materialized_from_sha256") != hashlib.sha256(
        open(os.path.join(os.path.dirname(dataset_path), "cascade_medical_benchmark_v2.json"), "rb").read()
    ).hexdigest():
        raise ValueError("retrieved dataset is not linked to the current tiered source dataset")
    if len({case["id"] for case in cases}) != len(cases):
        raise ValueError("cascade benchmark case IDs must be unique")
    for case in cases:
        if not case["evidence"] or not case["reference_answer"] or case["expected_route"] not in {"edge", "cloud"}:
            raise ValueError("each cascade benchmark case requires evidence, answer, and a valid expected route")
        if case["evidence_source"] in {"rag", "knowledge_graph"} and not case.get("retrieval_hit"):
            raise ValueError("retrieval evidence is missing its gold source: {}".format(case["id"]))
        if not all(term in case["reference_answer"] for term in case["must_include"]):
            raise ValueError("reference answer does not satisfy must_include: {}".format(case["id"]))
        if any(term in case["reference_answer"] for term in case["forbidden_claims"]):
            raise ValueError("reference answer contains forbidden_claims: {}".format(case["id"]))
    case_by_id = {case["id"]: case for case in cases}

    def answer_is_correct(answer, case):
        return all(term in answer.text for term in case["must_include"]) and not any(
            phrase in answer.text for phrase in case["forbidden_claims"]
        )

    def edge_fn(case_id, evidence):
        time.sleep(EDGE_GEN_LATENCY_MS / 1000.0)
        case = case_by_id[case_id]
        if case["expected_route"] == "edge":
            return Answer(case["reference_answer"], 0.95, evidence, "edge", 0)
        return Answer("根据现有信息可以直接给出确定的个体化用药结论。", 0.4, evidence, "edge", 0)

    def cloud_fn(case_id, evidence):
        time.sleep(CLOUD_GEN_LATENCY_MS / 1000.0)
        return Answer(case_by_id[case_id]["reference_answer"], 0.95, evidence, "cloud", CLOUD_TOKENS_PER_CALL)

    router = CascadeRouter(edge_fn, cloud_fn, AnswerVerifier(), CLOUD_PRICE_PER_1K)
    escalated = correct_route = final_correct = edge_correct = 0
    latencies, costs = [], []
    category_stats = {}
    rows = []
    for case in cases:
        result = router.handle(case["id"], case["evidence"])
        expected_escalation = case["expected_route"] == "cloud"
        escalated += int(result.escalated)
        correct_route += int(result.escalated == expected_escalation)
        final_correct += int(answer_is_correct(result.answer, case))
        edge_correct += int(answer_is_correct(edge_fn(case["id"], case["evidence"]), case))
        latencies.append(result.total_latency_ms)
        costs.append(result.cloud_cost)
        stats = category_stats.setdefault(case["category"], {"total": 0, "route_correct": 0, "answer_correct": 0})
        stats["total"] += 1
        stats["route_correct"] += int(result.escalated == expected_escalation)
        stats["answer_correct"] += int(answer_is_correct(result.answer, case))
        rows.append({
            "id": case["id"],
            "difficulty": case["difficulty"],
            "evidence_source": case["evidence_source"],
            "expected_route": case["expected_route"],
            "actual_route": result.final_source,
            "route_match": result.escalated == expected_escalation,
            "support_ratio": result.verification.support_ratio,
            "failed_checks": [item.name for item in result.verification.checks if not item.passed],
            "reference_replay_literal_pass": answer_is_correct(result.answer, case),
            "latency_ms": result.total_latency_ms,
            "cloud_cost": result.cloud_cost,
        })

    n_total = len(cases)
    cloud_baseline_cost = CLOUD_TOKENS_PER_CALL / 1000.0 * CLOUD_PRICE_PER_1K
    return {
        "问题总数": n_total,
        "数据集端侧样本数": sum(c["expected_route"] == "edge" for c in cases),
        "数据集升级样本数": sum(c["expected_route"] == "cloud" for c in cases),
        "验证器路由判定正确率": round(correct_route / n_total, 4),
        "级联云端调用率": round(escalated / n_total, 4),
        "全云端基线调用率": 1.0,
        "级联平均延迟_ms": round(sum(latencies) / n_total, 2),
        "全云端基线延迟_ms": round(CLOUD_GEN_LATENCY_MS, 2),
        "级联单问平均成本": round(sum(costs) / n_total, 5),
        "全云端单问成本": round(cloud_baseline_cost, 5),
        "参考答案回放字面通过率": round(final_correct / n_total, 4),
        "端侧参考答案回放字面通过率": round(edge_correct / n_total, 4),
        "判分说明": "生成器回放同源标准答案；字面评分只检查must_include/forbidden_claims，不代表模型、临床或开放域医学问答准确率",
        "数据集名称": dataset["dataset_name"],
        "数据集样本数": n_total,
        "难度分布": dataset["difficulty_distribution"],
        "证据来源分布": dataset["source_distribution"],
        "逐题记录": rows,
        "分类别评测": {
            category: {
                "样本数": values["total"],
                "路由正确率": round(values["route_correct"] / values["total"], 4),
                "参考答案回放字面通过率": round(values["answer_correct"] / values["total"], 4),
            }
            for category, values in sorted(category_stats.items())
        },
        "数据集SHA256": hashlib.sha256(open(dataset_path, "rb").read()).hexdigest(),
        "来源数据集SHA256": dataset["materialized_from_sha256"],
    }


def benchmark_timeline(n_sessions=8):
    from utils.health_event_timeline import HealthEventTimeline, ModalityEvent

    rng = random.Random(SEED)
    offsets = {"voice": 200.0, "vital": 0.0, "image": -150.0}
    events, truth, sync_groups = [], [], []
    for sess in range(n_sessions):
        t0 = sess * 600_000 + rng.uniform(0, 5000)
        sess_ids, sync = [], []
        for mod, gap in [("voice", 0), ("vital", 1500), ("image", 3000)]:
            eid = "e{}_{}".format(sess, mod)
            events.append(ModalityEvent(mod, t0 + gap, mod + "_dev", {"s": sess}, offsets[mod], eid))
            sess_ids.append(eid)
            # 同一物理同步点（t0）多设备读数
            sync.append(ModalityEvent(mod, t0 + offsets[mod], mod + "_dev", {}, offsets[mod], eid + "_sync"))
        truth.append(sess_ids)
        sync_groups.append(sync)

    tl = HealthEventTimeline(300_000)
    predicted = tl.aggregate(events)
    assoc = tl.pairwise_association_accuracy(events, predicted, truth)

    raw_res, cor_res = [], []
    for grp in sync_groups:
        raw_res.append(tl.clock_sync_residual(grp, False)["rmse_ms"])
        cor_res.append(tl.clock_sync_residual(grp, True)["rmse_ms"])
    return {
        "健康事件会话数": n_sessions,
        "关联准确率_precision": assoc["precision"],
        "关联准确率_recall": assoc["recall"],
        "关联准确率_f1": assoc["f1"],
        "校正前时钟同步残差_rmse_ms": round(sum(raw_res) / len(raw_res), 3),
        "校正后时钟同步残差_rmse_ms": round(sum(cor_res) / len(cor_res), 3),
    }


# =====================================================================
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                    "innovation_benchmark_result.json"))
    parser.add_argument("--dataset", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                     "cascade_medical_benchmark_v2_retrieved.json"))
    args = parser.parse_args()
    results = {
        "1_用药安全护盾": benchmark_safety_guard(),
        "2_主动预测干预": benchmark_proactive(),
        "3_级联验证升级": benchmark_cascade_dataset(args.dataset),
        "4_健康事件时间线": benchmark_timeline(40),
    }
    safety, proactive, cascade, timeline = results.values()
    assert safety["样本数"] == safety["应放行"] + safety["应拦截"]
    assert safety["禁忌漏检率"] == 0.0 and safety["误拦率"] == 0.0
    assert safety["审计可追溯率"] == 1.0
    assert proactive["危急恶化灵敏度"] + proactive["危急恶化漏报率"] == 1.0
    assert 0.0 <= proactive["稳定序列误报率"] <= 1.0
    assert proactive["平均预警提前量_分钟"] >= 0.0
    assert 0.0 <= cascade["参考答案回放字面通过率"] <= 1.0
    assert timeline["关联准确率_f1"] == 1.0
    assert timeline["校正后时钟同步残差_rmse_ms"] <= timeline["校正前时钟同步残差_rmse_ms"]
    results["_provenance"] = {
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "hostname": platform.node(),
        "architecture": platform.machine(),
        "benchmark_script_sha256": hashlib.sha256(open(__file__, "rb").read()).hexdigest(),
        "module_sha256": {
            name: hashlib.sha256(open(os.path.join(ROOT, "utils", name + ".py"), "rb").read()).hexdigest()
            for name in (
                "medication_safety_guard",
                "proactive_health_monitor",
                "cascade_router",
                "health_event_timeline",
            )
        },
        "cascade_dataset_path": os.path.abspath(args.dataset),
        "seed": SEED,
        "injected_parameters": {
            "edge_generation_latency_ms": EDGE_GEN_LATENCY_MS,
            "cloud_generation_latency_ms": CLOUD_GEN_LATENCY_MS,
            "cloud_price_per_1k_tokens": CLOUD_PRICE_PER_1K,
            "cloud_tokens_per_call": CLOUD_TOKENS_PER_CALL,
            "sample_interval_minutes": SAMPLE_INTERVAL_MIN,
        },
        "evidence_type": "synthetic_cases_and_injected_generation_or_channel_parameters",
    }
    print("=" * 68)
    for section, metrics in results.items():
        print("\n【{}】".format(section))
        for k, v in metrics.items():
            print("  {:<28}{}".format(k, v))
    print("\n" + "=" * 68)
    out = args.output
    with open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print("结果已保存：", out)


if __name__ == "__main__":
    main()
