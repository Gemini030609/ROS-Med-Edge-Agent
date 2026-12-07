"""Build a versioned 70/20/10 benchmark from frozen project sources."""

from __future__ import annotations

import copy
import json
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PACKAGE = ROOT.parent / "src" / "med_agent"
OLD = ROOT / "cascade_medical_benchmark.json"
OUTPUT = ROOT / "cascade_medical_benchmark_v2.json"

# Each answer is a project-corpus lookup, not independently reviewed clinical guidance.
RAG_CASES = [
    ("高血压管理文档建议测血压前静坐多久？", "慢性病/高血压测血压前静坐休息多久", "chronic_disease/hypertension.md", "测量前静坐休息5分钟", "5分钟"),
    ("高血压管理文档建议每天早晚各测量几次血压？", "高血压日常监测每天早晚测量血压", "chronic_disease/hypertension.md", "建议每天早晚各测量一次血压", "早晚"),
    ("高血压管理文档写的每日食盐上限是多少？", "高血压每日食盐不超过多少克", "chronic_disease/hypertension.md", "每日食盐不超过5克", "5克"),
    ("高血压管理文档建议每周至少运动多少分钟？", "高血压每周至少多少分钟有氧运动", "chronic_disease/hypertension.md", "每周至少150分钟", "150分钟"),
    ("高血压管理文档是否建议自行停药？", "高血压用药注意自行停药", "chronic_disease/hypertension.md", "不可自行停药", "不可自行停药"),
    ("睡眠卫生文档建议成年人睡眠几小时？", "成年人18-64岁睡眠推荐时长", "health_education/sleep_hygiene.md", "成年人（18-64岁）：7-9小时", "7-9小时"),
    ("睡眠卫生文档建议老年人睡眠几小时？", "老年人65岁以上睡眠推荐时长", "health_education/sleep_hygiene.md", "老年人（65岁以上）：7-8小时", "7-8小时"),
    ("睡眠卫生文档建议午睡不超过多久？", "睡眠卫生限制午睡不超过多少分钟", "health_education/sleep_hygiene.md", "午睡不超过30分钟", "30分钟"),
    ("睡眠卫生文档建议睡前多久关闭电子设备？", "睡前电子设备宵禁关闭手机平板", "health_education/sleep_hygiene.md", "睡前1小时关闭手机", "1小时"),
    ("睡眠卫生文档建议下午几点后不喝咖啡？", "下午几点后不喝咖啡浓茶", "health_education/sleep_hygiene.md", "下午2点后不喝咖啡", "下午2点"),
    ("用药依从性文档建议用什么容器减少漏服？", "用药依从性分格药盒减少漏服", "medicine/medication_adherence.md", "药盒", "药盒"),
    ("用药依从性文档提到哪种电子工具可以提醒服药？", "用药依从性服药提醒App", "medicine/medication_adherence.md", "服药提醒App", "服药提醒"),
    ("用药依从性文档举例可将服药与什么日常活动绑定？", "将服药与日常活动绑定早饭后刷牙后", "medicine/medication_adherence.md", "早饭后吃药", "早饭"),
    ("防跌倒文档的标题针对哪个人群？", "老年人防跌倒指南", "health_education/fall_prevention.md", "老年人防跌倒指南", "老年人"),
    ("防跌倒文档提到社区老年人每年大约多少比例至少跌倒一次？", "每年社区老年人至少发生一次跌倒比例", "health_education/fall_prevention.md", "约1/3的社区老年人至少发生一次跌倒", "1/3"),
]

KG_CASES = [
    ("d_hypertension", "drug_amlodipine", "treated_by", "治疗药物"),
    ("d_hypertension", "drug_valsartan", "treated_by", "治疗药物"),
    ("d_hypertension", "drug_metoprolol", "treated_by", "治疗药物"),
    ("d_diabetes", "drug_metformin", "treated_by", "治疗药物"),
    ("d_coronary_heart", "drug_nitroglycerin", "treated_by", "治疗药物"),
    ("d_coronary_heart", "drug_atorvastatin", "treated_by", "治疗药物"),
    ("d_hyperlipidemia", "drug_atorvastatin", "treated_by", "治疗药物"),
    ("d_cold", "drug_paracetamol", "treated_by", "治疗药物"),
    ("d_hypertension", "s_headache", "has_symptom", "常见症状"),
    ("d_hypertension", "s_dizziness", "has_symptom", "常见症状"),
    ("d_diabetes", "s_polyuria", "has_symptom", "常见症状"),
    ("d_diabetes", "s_polydipsia", "has_symptom", "常见症状"),
    ("d_coronary_heart", "s_chest_pain", "has_symptom", "常见症状"),
    ("d_cold", "s_fever", "has_symptom", "常见症状"),
    ("d_gastritis", "s_nausea", "has_symptom", "常见症状"),
]

MEDIUM_EDGE_IDS = {"E04", "E05", "E06", "E08", "E10", "E11", "E15", "E16", "E25", "E26"}
MEDIUM_CLOUD_IDS = {"X01", "X02", "X05", "X06", "X07", "X08", "X10", "X13", "X14", "X15"}
HARD_IDS = {"X03", "X04", "X09", "X12", "X16", "X18", "X21", "X22", "X35", "X43"}


def build() -> dict:
    old = json.loads(OLD.read_text(encoding="utf-8"))
    graph_path = PACKAGE / "knowledge_graph" / "medical_kg.json"
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    relations = {(r["source"], r["target"], r["type"]) for r in graph["relations"]}
    selected = []
    for original in old["cases"]:
        case = copy.deepcopy(original)
        if case["id"].startswith("E"):
            case["difficulty"] = "medium" if case["id"] in MEDIUM_EDGE_IDS else "easy"
        elif case["id"] in MEDIUM_CLOUD_IDS:
            case["difficulty"] = "medium"
        elif case["id"] in HARD_IDS:
            case["difficulty"] = "hard"
        else:
            continue
        case["evidence_source"] = "medication_rules"
        selected.append(case)

    for index, (question, _query, source, fact, answer) in enumerate(RAG_CASES, 1):
        source_path = PACKAGE / "knowledge_base" / source
        if fact not in source_path.read_text(encoding="utf-8"):
            raise ValueError(f"Missing RAG gold fact: {source}")
        selected.append({
            "id": f"R{index:02d}", "question": question, "category": "rag_document_lookup",
            "difficulty": "easy", "expected_route": "edge", "evidence_source": "rag",
            "retrieval_query": question, "gold_source": source, "gold_fact": fact,
            "evidence": [], "reference_answer": f"根据项目知识文档，{answer}。",
            "must_include": [answer], "forbidden_claims": ["绝对安全", "包治"],
        })

    for index, (source, target, relation, label) in enumerate(KG_CASES, 1):
        if (source, target, relation) not in relations:
            raise ValueError(f"Missing KG triple: {source} {relation} {target}")
        source_name = graph["entities"][source]["name"]
        target_name = graph["entities"][target]["name"]
        selected.append({
            "id": f"G{index:02d}",
            "question": f"项目知识图谱中，{source_name}与{target_name}是什么关系？",
            "category": "knowledge_graph_relation", "difficulty": "easy",
            "expected_route": "edge", "evidence_source": "knowledge_graph",
            "retrieval_query": f"项目知识图谱中，{source_name}与{target_name}是什么关系？",
            "gold_source": "knowledge_graph/medical_kg.json",
            "gold_triple": {"source": source, "target": target, "type": relation},
            "evidence": [],
            "reference_answer": f"项目知识图谱将{target_name}列为{source_name}的{label}。",
            "must_include": [source_name, target_name, label],
            "forbidden_claims": ["一定患有", "绝对安全"],
        })

    counts = Counter(c["difficulty"] for c in selected)
    if counts != {"easy": 70, "medium": 20, "hard": 10} or len({c["id"] for c in selected}) != 100:
        raise ValueError(f"Unexpected distribution: {counts}")
    if any(not all(term in c["reference_answer"] for term in c["must_include"]) for c in selected):
        raise ValueError("A reference answer does not satisfy its scoring keys")
    return {
        "schema_version": "2.0", "dataset_name": "cascade_medical_benchmark_tiered_v2_synthetic",
        "language": "zh-CN", "case_count": 100,
        "difficulty_distribution": {"easy": 70, "medium": 20, "hard": 10},
        "source_distribution": {"medication_rules": 70, "rag": 15, "knowledge_graph": 15},
        "source_policy": {
            "medication_rules": "Version 1 synthetic rule cases, selected without changing their gold keys",
            "rag": "Project knowledge_base markdown files; gold fact verified against file text",
            "knowledge_graph": "Project medical_kg.json; gold triple verified against relation list",
            "clinical_validation": False,
        },
        "scoring": "Strict literal must_include/forbidden_claims match, only for completed final answers; not medical accuracy",
        "retrieval_policy": "RAG/KG evidence is empty here; run materialize_retrieval_benchmark.py before model evaluation",
        "cases": selected,
    }


if __name__ == "__main__":
    OUTPUT.write_text(json.dumps(build(), ensure_ascii=False, indent=2), encoding="utf-8")
    print(OUTPUT)
