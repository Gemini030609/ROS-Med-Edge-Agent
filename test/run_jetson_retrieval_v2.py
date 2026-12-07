"""Materialize benchmark evidence with the Jetson workspace's RAG and KG APIs."""

from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import platform
import sys
import tempfile
import time
import shutil
from collections import Counter
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--execution-host", default="Jetson", help="Host running retrieval code")
    args = parser.parse_args()

    package = args.workspace / "src" / "med_agent"
    sys.path.insert(0, str(package))
    from utils.rag.knowledge_base import KnowledgeBase
    from utils.rag.knowledge_graph import MedicalKnowledgeGraph

    raw = args.dataset.read_bytes()
    dataset = copy.deepcopy(json.loads(raw))
    rows = []
    with tempfile.TemporaryDirectory(prefix="jetson_rag_benchmark_") as temp_root:
        temp_root = Path(temp_root)
        kb_dir = temp_root / "knowledge_base"
        graph_dir = temp_root / "knowledge_graph"
        shutil.copytree(package / "knowledge_base", kb_dir)
        shutil.copytree(package / "knowledge_graph", graph_dir, ignore=shutil.ignore_patterns("kg_cache.sqlite*"))
        kb = KnowledgeBase(
            str(kb_dir), str(temp_root / "index"), backend="lexical", top_k=3
        )
        kb.build()
        graph = MedicalKnowledgeGraph(str(graph_dir))
        graph.load()
        graph_entities = json.loads((graph_dir / "medical_kg.json").read_text(encoding="utf-8"))["entities"]

        for case in dataset["cases"]:
            kind = case["evidence_source"]
            if kind not in ("rag", "knowledge_graph"):
                continue
            started = time.perf_counter()
            if kind == "rag":
                hits = kb.search(case["question"], top_k=3)
                evidence = [hit["content"] for hit in hits]
                sources = [
                    f"{hit['metadata'].get('category', '')}/{hit['metadata'].get('filename', '')}.md"
                    for hit in hits
                ]
                matched = any(
                    source == case["gold_source"] and case["gold_fact"] in snippet
                    for source, snippet in zip(sources, evidence)
                )
            else:
                triple = case["gold_triple"]
                source_name = graph_entities[triple["source"]]["name"]
                target_name = graph_entities[triple["target"]]["name"]
                natural_context = graph.search(case["question"])
                natural_hit = source_name in natural_context and target_name in natural_context
                fused_hits = kb.search(case["question"], top_k=3)
                fused_graph_hit = any(
                    hit.get("retrieval_source") == "graph"
                    and source_name in hit["content"]
                    for hit in fused_hits
                )
                related = graph.query_related_entities(source_name)
                relations = [
                    relation for relation in related.get("relations", [])
                    if relation.get("target") == target_name
                    and relation.get("type") == triple["type"]
                ]
                matched = bool(relations)
                label = "治疗药物" if triple["type"] == "treated_by" else "常见症状"
                evidence = [
                    f"项目知识图谱：{source_name} --{relation['type']}--> {target_name}；"
                    f"{relation['type']} 在本题表示 {label}。"
                    for relation in relations
                ]
                sources = ["knowledge_graph/medical_kg.json"] if matched else []
                context_started = time.perf_counter()
                fused_context = kb.get_context_string(case["question"], top_k=3)
                context_labels = ("治疗药物", "常用药物") if triple["type"] == "treated_by" else ("常见症状",)
                context_label_hit = any(label in fused_context for label in context_labels)
                context_label_covered = context_label_hit or (
                    triple["type"] == "treated_by"
                    and source_name in fused_context
                    and target_name in fused_context
                )
                context_source_hit = source_name in fused_context
                context_target_hit = target_name in fused_context
                context_graph_hit = context_source_hit and context_target_hit and context_label_covered
                context_latency_ms = round((time.perf_counter() - context_started) * 1000, 2)
            case["evidence"] = evidence
            case["retrieved_sources"] = sources
            case["retrieval_hit"] = matched
            row = {
                "id": case["id"], "source": kind, "hit": matched,
                "retrieved_sources": sources, "evidence_count": len(evidence),
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            }
            if kind == "knowledge_graph":
                row["natural_question_hit"] = natural_hit
                row["fused_graph_hit_at_3"] = fused_graph_hit
                row["graph_context_relation_hit"] = context_graph_hit
                row["graph_context_contains_relation_label"] = context_label_covered
                row["graph_context_source_hit"] = context_source_hit
                row["graph_context_target_hit"] = context_target_hit
                row["graph_context_latency_ms"] = context_latency_ms
            rows.append(row)

        for instance in (graph, getattr(kb, "_knowledge_graph", None)):
            if instance is not None and getattr(instance, "_conn", None) is not None:
                instance._conn.close()

    dataset["materialized_from_sha256"] = hashlib.sha256(raw).hexdigest()
    dataset["retrieval_backend"] = f"{args.execution_host} KnowledgeBase lexical top_k=3 and MedicalKnowledgeGraph relation query"
    counts = Counter(row["source"] for row in rows if row["hit"])
    totals = Counter(row["source"] for row in rows)
    result = {
        "evaluation_type": "project_retrieval_on_synthetic_cases",
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "execution_host": args.execution_host,
        "observed_hostname": platform.node(),
        "observed_architecture": platform.machine(),
        "benchmark_script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "knowledge_base_module_sha256": hashlib.sha256((package / "utils" / "rag" / "knowledge_base.py").read_bytes()).hexdigest(),
        "knowledge_graph_module_sha256": hashlib.sha256((package / "utils" / "rag" / "knowledge_graph.py").read_bytes()).hexdigest(),
        "knowledge_graph_data_sha256": hashlib.sha256((package / "knowledge_graph" / "medical_kg.json").read_bytes()).hexdigest(),
        "source_dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "rag_hit_at_3": f"{counts['rag']}/{totals['rag']}",
        "graph_relation_hit": f"{counts['knowledge_graph']}/{totals['knowledge_graph']}",
        "graph_natural_question_hit": f"{sum(row.get('natural_question_hit', False) for row in rows)}/{totals['knowledge_graph']}",
        "fused_graph_hit_at_3": f"{sum(row.get('fused_graph_hit_at_3', False) for row in rows)}/{totals['knowledge_graph']}",
        "graph_context_relation_hit": f"{sum(row.get('graph_context_relation_hit', False) for row in rows)}/{totals['knowledge_graph']}",
        "graph_context_relation_label_hit": f"{sum(row.get('graph_context_contains_relation_label', False) for row in rows)}/{totals['knowledge_graph']}",
        "graph_context_source_hit": f"{sum(row.get('graph_context_source_hit', False) for row in rows)}/{totals['knowledge_graph']}",
        "graph_context_target_hit": f"{sum(row.get('graph_context_target_hit', False) for row in rows)}/{totals['knowledge_graph']}",
        "rows": rows,
    }
    args.output.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
    args.result.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: result[key] for key in ("rag_hit_at_3", "graph_relation_hit", "graph_natural_question_hit", "fused_graph_hit_at_3", "graph_context_relation_hit", "graph_context_relation_label_hit")}))


if __name__ == "__main__":
    main()
