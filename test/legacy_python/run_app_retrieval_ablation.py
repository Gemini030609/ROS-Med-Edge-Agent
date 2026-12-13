"""Paired retrieval ablation for a selected application RAG directory and graph."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import platform
import shutil
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent
WORKSPACE = ROOT.parent
PACKAGE = WORKSPACE / "src" / "med_agent"
DATASET = ROOT / "cascade_medical_benchmark_v2.json"
OUTPUT = ROOT / "app_retrieval_ablation_current.json"
sys.path.insert(0, str(PACKAGE))

from utils.rag.knowledge_base import KnowledgeBase  # noqa: E402
from run_app_graph_retrieval import RELATIONS, select_cases  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_files(kb_dir: Path) -> list[dict]:
    return [
        {"path": path.relative_to(kb_dir).as_posix(), "sha256": sha256(path)}
        for path in sorted(kb_dir.rglob("*"))
        if path.is_file() and path.suffix.lower() in {".md", ".json"}
    ]


def has_gold_document(hits: list[dict], case: dict) -> bool:
    expected_source = case["gold_source"]
    expected_fact = case["gold_fact"]
    return any(
        f"{hit['metadata'].get('category', '')}/{hit['metadata'].get('filename', '')}.md"
        == expected_source
        and expected_fact in hit.get("content", "")
        for hit in hits
    )


def has_direct_relation(graph_section: str, case: dict) -> bool:
    source_heading = f"疾病: {case['source_name']}"
    relation_heading = f"{RELATIONS[case['relation_type']]}: "
    for block in graph_section.split("\n---\n"):
        lines = block.splitlines()
        if not lines or lines[0] != source_heading:
            continue
        for line in lines[1:]:
            if line.startswith(relation_heading):
                targets = {target.strip() for target in line[len(relation_heading):].split(",")}
                return case["target_name"] in targets
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb-dir", type=Path, default=PACKAGE / "knowledge_base")
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--backend", choices=("lexical", "auto", "milvus_lite"), default="lexical")
    parser.add_argument("--top-k", type=int, default=3)
    args = parser.parse_args()
    kb_source = args.kb_dir.expanduser().resolve()
    if args.top_k < 1:
        parser.error("--top-k must be positive")
    app_graph_path = kb_source / "medical_graph.json"
    if not app_graph_path.is_file():
        parser.error(f"application graph is missing: {app_graph_path}")
    input_files = source_files(kb_source)
    raw_dataset = args.dataset.read_bytes()
    dataset = json.loads(raw_dataset)
    rag_cases = [case for case in dataset["cases"] if case.get("evidence_source") == "rag"]
    app_graph = json.loads(app_graph_path.read_text(encoding="utf-8"))
    graph_cases = select_cases(app_graph)
    rows = []

    with tempfile.TemporaryDirectory(prefix="medagent_app_retrieval_ablation_") as temp:
        temp = Path(temp)
        kb_dir = temp / "knowledge_base"
        shutil.copytree(kb_source, kb_dir, ignore=shutil.ignore_patterns("kg_cache.sqlite*"))
        kb = KnowledgeBase(str(kb_dir), str(temp / "index"), backend=args.backend, top_k=args.top_k)
        kb.build()

        masked_dir = temp / "masked_knowledge_base"
        shutil.copytree(kb_source, masked_dir, ignore=shutil.ignore_patterns("kg_cache.sqlite*"))
        masked_path = masked_dir / "medical_graph.json"
        masked_graph = json.loads(masked_path.read_text(encoding="utf-8"))
        selected_edges = {
            (case["source_id"], case["target_id"], case["relation_type"])
            for case in graph_cases
        }
        masked_graph["relations"] = [
            relation for relation in masked_graph["relations"]
            if (relation["source"], relation["target"], relation["type"]) not in selected_edges
        ]
        if len(app_graph["relations"]) - len(masked_graph["relations"]) != len(selected_edges):
            raise ValueError("masked graph did not remove exactly the selected direct relations")
        masked_path.write_text(json.dumps(masked_graph, ensure_ascii=False), encoding="utf-8")
        masked_kb = KnowledgeBase(str(masked_dir), str(temp / "masked_index"), backend=args.backend, top_k=args.top_k)
        masked_kb.build()
        active_backend = "milvus_lite" if kb._milvus_retriever is not None else "lexical"
        masked_backend = "milvus_lite" if masked_kb._milvus_retriever is not None else "lexical"
        if active_backend != masked_backend:
            raise RuntimeError("original and masked knowledge bases selected different backends")

        for case in rag_cases:
            conditions = {}
            for include_graph in (False, True):
                started = time.perf_counter()
                hits = kb.search(case["question"], top_k=args.top_k, include_graph=include_graph)
                conditions["rag_plus_graph" if include_graph else "rag_only"] = {
                    "gold_hit": has_gold_document(hits, case),
                    "retrieved_sources": [
                        f"{hit['metadata'].get('category', '')}/{hit['metadata'].get('filename', '')}.md"
                        if hit.get("retrieval_source") != "graph"
                        else f"graph/{hit['metadata'].get('filename', '')}"
                        for hit in hits
                    ],
                    "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                }
            rows.append({"id": case["id"], "source": "rag_document", **conditions})

        for case in graph_cases:
            conditions = {}
            for condition, instance, include_graph in (
                ("rag_only", kb, False),
                ("rag_plus_graph", kb, True),
                ("masked_graph", masked_kb, True),
            ):
                started = time.perf_counter()
                context = instance.get_context_string(case["question"], top_k=args.top_k, include_graph=include_graph)
                graph_section = context.split("[知识图谱扩展]\n", 1)[1] if "[知识图谱扩展]\n" in context else ""
                conditions[condition] = {
                    "target_hit": case["target_name"] in context,
                    "target_in_graph_section": case["target_name"] in graph_section,
                    "direct_relation_hit": has_direct_relation(graph_section, case),
                    "graph_section_present": bool(graph_section),
                    "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                }
            rows.append({
                "id": case["id"],
                "source": "app_graph_relation",
                "question": case["question"],
                "relation_type": case["relation_type"],
                "source_name": case["source_name"],
                "target_name": case["target_name"],
                **conditions,
            })

        for instance in (kb, masked_kb):
            if instance._knowledge_graph is not None and instance._knowledge_graph._conn is not None:
                instance._knowledge_graph._conn.close()

    rag_rows = [row for row in rows if row["source"] == "rag_document"]
    graph_rows = [row for row in rows if row["source"] == "app_graph_relation"]
    summary = {
        "rag_document_gold_hit": {
            condition: f"{sum(row[condition]['gold_hit'] for row in rag_rows)}/{len(rag_rows)}"
            for condition in ("rag_only", "rag_plus_graph")
        },
        "app_graph_target_hit": {
            condition: f"{sum(row[condition]['target_hit'] for row in graph_rows)}/{len(graph_rows)}"
            for condition in ("rag_only", "rag_plus_graph")
        },
        "app_graph_target_in_graph_section": {
            condition: f"{sum(row[condition]['target_in_graph_section'] for row in graph_rows)}/{len(graph_rows)}"
            for condition in ("rag_only", "rag_plus_graph", "masked_graph")
        },
        "app_graph_direct_relation_hit": {
            condition: f"{sum(row[condition]['direct_relation_hit'] for row in graph_rows)}/{len(graph_rows)}"
            for condition in ("rag_only", "rag_plus_graph", "masked_graph")
        },
        "app_graph_section_present": {
            condition: f"{sum(row[condition]['graph_section_present'] for row in graph_rows)}/{len(graph_rows)}"
            for condition in ("rag_only", "rag_plus_graph")
        },
        "case_counts": {"rag_document": len(rag_rows), "app_graph_relation": len(graph_rows)},
    }
    result = {
        "schema_version": "1.1",
        "evaluation_type": "application_rag_graph_paired_retrieval_ablation",
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "hostname": platform.node(),
        "architecture": platform.machine(),
        "workspace": str(WORKSPACE),
        "knowledge_base_directory": str(kb_source),
        "knowledge_base_files": input_files,
        "requested_backend": args.backend,
        "active_backend": active_backend,
        "top_k": args.top_k,
        "benchmark_script_sha256": sha256(Path(__file__)),
        "conditions": {
            "rag_only": "KnowledgeBase.search/get_context_string(include_graph=False)",
            "rag_plus_graph": "KnowledgeBase.search/get_context_string(include_graph=True)",
            "masked_graph": "Same application graph with the 15 selected direct triples removed in a temporary copy",
        },
        "dataset_sha256": sha256(args.dataset),
        "knowledge_base_module_sha256": sha256(PACKAGE / "utils" / "rag" / "knowledge_base.py"),
        "knowledge_graph_module_sha256": sha256(PACKAGE / "utils" / "rag" / "knowledge_graph.py"),
        "application_graph_sha256": sha256(app_graph_path),
        "application_graph_entity_count": len(app_graph["entities"]),
        "application_graph_relation_count": len(app_graph["relations"]),
        "summary": summary,
        "rows": rows,
        "limitations": [
            "Execution host and architecture identify where this run actually occurred; an off-device run is not Jetson evidence.",
            "Questions and gold facts are derived from project documents or the selected application graph.",
            "This measures retrieval/context inclusion only; no language-model answer quality or clinical accuracy is measured.",
            "The application graph may differ from the standalone medical_kg.json used by prior retrieval runs.",
            "Timing excludes index construction, ROS integration, and model generation.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
