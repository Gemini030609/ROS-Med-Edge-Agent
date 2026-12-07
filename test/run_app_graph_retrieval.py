"""Check graph evidence through the KnowledgeBase interface used by the agent."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import shutil
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


RELATIONS = {"症状": "常见症状", "常用药物": "常用药物", "并发症": "并发症"}


def select_cases(graph: dict) -> list[dict]:
    entities = graph["entities"]
    cases = []
    for relation_type, label in RELATIONS.items():
        seen_sources = set()
        for relation in graph["relations"]:
            if relation["type"] != relation_type or relation["source"] in seen_sources:
                continue
            source = entities[relation["source"]]
            target = entities[relation["target"]]
            question = f"项目知识库中，{source['name']}的{label}有哪些？"
            if target["name"] in question:
                continue
            cases.append({
                "id": f"{relation_type}-{len(seen_sources) + 1}",
                "question": question,
                "relation_type": relation_type,
                "source_id": relation["source"],
                "source_name": source["name"],
                "target_id": relation["target"],
                "target_name": target["name"],
            })
            seen_sources.add(relation["source"])
            if len(seen_sources) == 5:
                break
        if len(seen_sources) != 5:
            raise ValueError(f"need five distinct source entities for {relation_type}")
    return cases


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    package = args.workspace.resolve() / "src" / "med_agent"
    source_graph = package / "knowledge_base" / "medical_graph.json"
    graph = json.loads(source_graph.read_text(encoding="utf-8"))
    cases = select_cases(graph)
    sys.path.insert(0, str(package))
    from utils.rag.knowledge_base import KnowledgeBase

    with tempfile.TemporaryDirectory(prefix="medagent_app_graph_") as temporary:
        temporary = Path(temporary)
        kb_dir = temporary / "knowledge_base"
        shutil.copytree(package / "knowledge_base", kb_dir)
        kb = KnowledgeBase(str(kb_dir), str(temporary / "index"), backend="lexical", top_k=2)
        kb.build()
        rows = []
        for case in cases:
            started = time.perf_counter()
            context = kb.get_context_string(case["question"], top_k=2)
            graph_context = context.split("[知识图谱扩展]\n", 1)[-1] if "[知识图谱扩展]\n" in context else ""
            rows.append({
                **case,
                "graph_extension_present": bool(graph_context),
                "target_in_graph_extension": case["target_name"] in graph_context,
                "latency_ms": round((time.perf_counter() - started) * 1000, 3),
            })
        if kb._knowledge_graph is not None and kb._knowledge_graph._conn is not None:
            kb._knowledge_graph._conn.close()

    hits = Counter(row["relation_type"] for row in rows if row["target_in_graph_extension"])
    result = {
        "evaluation_type": "synthetic_app_knowledge_base_graph_context",
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "hostname": platform.node(),
        "architecture": platform.machine(),
        "knowledge_base_module_sha256": hashlib.sha256((package / "utils" / "rag" / "knowledge_base.py").read_bytes()).hexdigest(),
        "knowledge_graph_module_sha256": hashlib.sha256((package / "utils" / "rag" / "knowledge_graph.py").read_bytes()).hexdigest(),
        "app_graph_data_sha256": hashlib.sha256(source_graph.read_bytes()).hexdigest(),
        "graph_entity_count": len(graph["entities"]),
        "graph_relation_count": len(graph["relations"]),
        "backend": "KnowledgeBase lexical top_k=2 with bundled medical_graph.json",
        "case_count": len(rows),
        "target_hit_by_relation": {kind: f"{hits[kind]}/5" for kind in RELATIONS},
        "rows": rows,
        "limitations": [
            "Queries and targets are derived from the same bundled graph; this tests the application retrieval path, not independent medical accuracy.",
            "Only direct stored relations and lexical retrieval are exercised; no ROS node, model generation, entity disambiguation, or open-domain recall.",
            "Timing includes KnowledgeBase search and graph context generation, but excludes index construction and model generation.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"case_count": len(rows), "target_hit_by_relation": result["target_hit_by_relation"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
