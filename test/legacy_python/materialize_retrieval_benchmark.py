"""Use the project's RAG and KG APIs to attach retrieved evidence to v2 cases."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PACKAGE = ROOT.parent / "src" / "med_agent"
sys.path.insert(0, str(PACKAGE))
from utils.rag.knowledge_base import KnowledgeBase  # noqa: E402
from utils.rag.knowledge_graph import MedicalKnowledgeGraph  # noqa: E402


SOURCE = ROOT / "cascade_medical_benchmark_v2.json"
OUTPUT = ROOT / "cascade_medical_benchmark_v2_retrieved.json"
RESULT = ROOT / "retrieval_benchmark_v2_result.json"


def run() -> tuple[dict, dict]:
    raw = SOURCE.read_bytes()
    dataset = copy.deepcopy(json.loads(raw))
    rows = []
    with tempfile.TemporaryDirectory(prefix="medagent_retrieval_") as temp:
        temp_path = Path(temp)
        kb_dir = temp_path / "knowledge_base"
        graph_dir = temp_path / "knowledge_graph"
        shutil.copytree(PACKAGE / "knowledge_base", kb_dir)
        graph_dir.mkdir()
        shutil.copy2(PACKAGE / "knowledge_graph" / "medical_kg.json", graph_dir / "medical_kg.json")
        kb = KnowledgeBase(str(kb_dir), str(temp_path / "index"), backend="lexical", top_k=3)
        kb.build()
        graph = MedicalKnowledgeGraph(str(graph_dir))
        graph.load()

        for case in dataset["cases"]:
            kind = case["evidence_source"]
            if kind == "medication_rules":
                continue
            started = time.perf_counter()
            query = case["question"]
            if kind == "rag":
                hits = kb.search(query, top_k=3)
                snippets = [hit["content"] for hit in hits]
                sources = [
                    f"{hit['metadata'].get('category', '')}/{hit['metadata'].get('filename', '')}.md"
                    for hit in hits
                ]
                matched = any(
                    source == case["gold_source"] and case["gold_fact"] in snippet
                    for source, snippet in zip(sources, snippets)
                )
                case["evidence"] = snippets
                case["retrieved_sources"] = sources
            else:
                triple = case["gold_triple"]
                source_name = graph._get_entity(triple["source"])["name"]
                related = graph.query_related_entities(source_name)
                target_name = graph._get_entity(triple["target"])["name"]
                relation_hits = [
                    relation for relation in related.get("relations", [])
                    if relation.get("target") == target_name and relation.get("type") == triple["type"]
                ]
                matched = bool(relation_hits)
                case["evidence"] = [
                    f"项目知识图谱：{source_name} --{relation['type']}--> {relation['target']}；"
                    f"{relation['type']} 在本题表示 {'治疗药物' if relation['type'] == 'treated_by' else '常见症状'}。"
                    for relation in relation_hits
                ]
                case["retrieved_sources"] = ["knowledge_graph/medical_kg.json"] if matched else []
            case["retrieval_hit"] = matched
            rows.append({
                "id": case["id"], "source": kind, "hit": matched,
                "retrieved_sources": case["retrieved_sources"],
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "evidence_count": len(case["evidence"]),
            })
        if kb._knowledge_graph is not None and kb._knowledge_graph._conn is not None:
            kb._knowledge_graph._conn.close()
        graph._conn.close()

    dataset["materialized_from_sha256"] = hashlib.sha256(raw).hexdigest()
    dataset["retrieval_backend"] = "project KnowledgeBase lexical top_k=3 and MedicalKnowledgeGraph relation query"
    hits = Counter(row["source"] for row in rows if row["hit"])
    result = {
        "evaluation_type": "synthetic_project_retrieval_validation",
        "source_dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "case_count": len(dataset["cases"]),
        "rag_hit_at_3": f"{hits['rag']}/15",
        "graph_relation_hit": f"{hits['knowledge_graph']}/15",
        "rows": rows,
        "limitations": [
            "Synthetic questions derived from project source material; no independent clinical review.",
            "RAG hit requires gold document and exact gold fact in a top-3 chunk.",
            "KG hit checks a stored direct relation; it is not multi-hop reasoning.",
        ],
    }
    return dataset, result


if __name__ == "__main__":
    dataset, result = run()
    OUTPUT.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
    RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: result[key] for key in ("case_count", "rag_hit_at_3", "graph_relation_hit")}, ensure_ascii=False))
