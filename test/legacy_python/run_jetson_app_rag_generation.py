"""Paired model responses using the application's document and graph context."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import shutil
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PACKAGE = ROOT.parent / "src" / "med_agent"
for _candidate in (PACKAGE, Path.home() / "Desktop" / "med-agent_ws" / "src" / "med_agent"):
    if _candidate.is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))
sys.path.insert(0, str(PACKAGE))

from utils.rag.knowledge_base import KnowledgeBase  # noqa: E402
from run_app_graph_retrieval import RELATIONS, select_cases  # noqa: E402
from run_app_retrieval_ablation import has_direct_relation, has_gold_document, source_files  # noqa: E402


CONDITIONS = ("no_retrieval", "rag_only", "rag_plus_graph")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_cases(dataset: dict, graph: dict) -> list[dict]:
    cases = []
    for case in dataset["cases"]:
        if case.get("evidence_source") == "rag":
            cases.append({
                "id": case["id"],
                "kind": "document",
                "question": case["question"],
                "difficulty": case.get("difficulty"),
                "gold_source": case["gold_source"],
                "gold_fact": case["gold_fact"],
                "must_include": case["must_include"],
                "forbidden_claims": case["forbidden_claims"],
            })
    for index, case in enumerate(select_cases(graph), 1):
        cases.append({**case, "id": f"G{index:02d}", "kind": "application_graph", "difficulty": "easy"})
    return cases


def prepare_contexts(kb: KnowledgeBase, cases: list[dict], top_k: int) -> list[dict]:
    prepared = []
    for case in cases:
        conditions = {"no_retrieval": {"context": "", "retrieval_ms": 0.0}}
        for name, include_graph in (("rag_only", False), ("rag_plus_graph", True)):
            started = time.perf_counter()
            if hasattr(kb, "_knowledge_graph") and kb._knowledge_graph is not None:
                context = kb.get_context_string(case["question"], top_k=top_k, include_graph=include_graph)
            else:
                context = kb.get_context_string(case["question"], top_k=top_k)
            hits = list(getattr(kb, "_last_search_results", []))
            if not hits:
                hits = kb.search(case["question"], top_k=top_k)
            graph_section = context.split("[知识图谱扩展]\n", 1)[1] if "[知识图谱扩展]\n" in context else ""
            evidence_hit = (
                has_gold_document(hits, case) if case["kind"] == "document"
                else has_direct_relation(graph_section, case)
            )
            conditions[name] = {
                "context": context,
                "retrieval_ms": round((time.perf_counter() - started) * 1000, 3),
                "evidence_hit": evidence_hit,
                "graph_section_present": bool(graph_section),
            }
        prepared.append({"case": case, "conditions": conditions})
    return prepared


def prompt_for(question: str, context: str) -> str:
    return (
        "请用中文直接回答问题，不输出推理过程。可以参考下面的项目资料；"
        "没有资料时可依据已有知识回答，不确定时明确说明。不要编造项目资料，"
        "也不要给出绝对安全或保证有效的承诺。\n"
        f"问题：{question}\n"
        f"项目资料：{context if context else '无'}"
    )


def literal_pass(answer: str, case: dict) -> bool:
    if case["kind"] == "document":
        return all(term in answer for term in case["must_include"]) and not any(
            term in answer for term in case["forbidden_claims"]
        )
    return case["target_name"] in answer


def call_model(endpoint: str, prompt: str, max_tokens: int, timeout: int) -> dict:
    payload = {
        "model": "local",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": max_tokens,
        "stream": False,
    }
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.load(response)
        choice = result["choices"][0]
        return {
            "answer": choice["message"].get("content") or "",
            "finish_reason": choice.get("finish_reason"),
            "usage": result.get("usage") or {},
            "error": None,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }
    except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as exc:
        return {
            "answer": "", "finish_reason": None, "usage": {},
            "error": f"{type(exc).__name__}: {exc}",
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }


def summarize(rows: list[dict], cases: list[dict]) -> dict:
    summary = {}
    for kind in ("document", "application_graph"):
        for condition in CONDITIONS:
            subset = [row for row in rows if row["kind"] == kind and row["condition"] == condition]
            latencies = [row["generation_ms"] for row in subset if row["error"] is None]
            summary[f"{kind}/{condition}"] = {
                "completed": len(subset),
                "expected": sum(case["kind"] == kind for case in cases),
                "successful_calls": sum(row["error"] is None for row in subset),
                "truncated_calls": sum(row["finish_reason"] == "length" for row in subset),
                "literal_task_pass": sum(row["literal_task_pass"] for row in subset),
                "mean_generation_ms": round(statistics.mean(latencies), 2) if latencies else None,
            }
    return summary


def main() -> None:
    global PACKAGE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb-dir", type=Path, required=True)
    parser.add_argument("--package-dir", type=Path, default=PACKAGE,
                        help="med_agent package directory on the execution host")
    parser.add_argument("--graph-path", type=Path, default=None,
                        help="Optional graph JSON. If omitted, run document-only conditions.")
    parser.add_argument("--dataset", type=Path, default=ROOT / "cascade_medical_benchmark_v2.json")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--backend", choices=("auto", "lexical", "milvus_lite"), default="auto")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--model", required=True, help="Exact GGUF path or filename served by the endpoint")
    parser.add_argument("--server-config", required=True, help="Actual llama-server flags, for example -ngl 99 -c 2048 -t 4")
    parser.add_argument("--endpoint", default="http://127.0.0.1:18080/v1/chat/completions")
    parser.add_argument("--max-tokens", type=int, default=220)
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    if args.top_k < 1 or args.max_tokens < 1:
        parser.error("--top-k and --max-tokens must be positive")
    PACKAGE = args.package_dir.expanduser().resolve()
    if str(PACKAGE) not in sys.path:
        sys.path.insert(0, str(PACKAGE))
    kb_dir = args.kb_dir.expanduser().resolve()
    graph_path = (args.graph_path.expanduser().resolve() if args.graph_path else kb_dir / "medical_graph.json")
    graph = json.loads(graph_path.read_text(encoding="utf-8")) if graph_path.is_file() else {"entities": {}, "relations": []}
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    cases = make_cases(dataset, graph) if graph_path.is_file() else [
        {
            "id": case["id"], "kind": "document", "question": case["question"],
            "difficulty": case.get("difficulty"), "gold_source": case["gold_source"],
            "gold_fact": case["gold_fact"], "must_include": case["must_include"],
            "forbidden_claims": case["forbidden_claims"],
        }
        for case in dataset["cases"] if case.get("evidence_source") == "rag"
    ]
    expected_cases = Counter({"document": 15}) if not graph_path.is_file() else Counter({"document": 15, "application_graph": 15})
    if Counter(case["kind"] for case in cases) != expected_cases:
        raise ValueError(f"unexpected case counts: {Counter(case['kind'] for case in cases)}")

    with tempfile.TemporaryDirectory(prefix="medagent_paired_generation_") as temp:
        temp = Path(temp)
        copied_kb_dir = temp / "knowledge_base"
        shutil.copytree(kb_dir, copied_kb_dir, ignore=shutil.ignore_patterns("kg_cache.sqlite*"))
        kb = KnowledgeBase(str(copied_kb_dir), str(temp / "index"), backend=args.backend, top_k=args.top_k)
        kb.build()
        active_backend = "milvus_lite" if kb._milvus_retriever is not None else "lexical"
        prepared = prepare_contexts(kb, cases, args.top_k)
        knowledge_graph = getattr(kb, "_knowledge_graph", None)
        if knowledge_graph is not None and getattr(knowledge_graph, "_conn", None) is not None:
            knowledge_graph._conn.close()

    config = {
        "model": args.model,
        "server_config": args.server_config,
        "endpoint": args.endpoint,
        "max_tokens": args.max_tokens,
        "requested_backend": args.backend,
        "active_backend": active_backend,
        "top_k": args.top_k,
        "dataset_sha256": sha256(args.dataset),
            "graph_sha256": sha256(graph_path) if graph_path.is_file() else None,
        "knowledge_base_files": source_files(kb_dir),
        "knowledge_base_module_sha256": sha256(PACKAGE / "utils" / "rag" / "knowledge_base.py"),
        "knowledge_graph_module_sha256": sha256(PACKAGE / "utils" / "rag" / "knowledge_graph.py"),
        "script_sha256": sha256(Path(__file__)),
    }
    config_hash = hashlib.sha256(json.dumps(config, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    checkpoint = args.output.with_suffix(".jsonl")
    rows = [json.loads(line) for line in checkpoint.read_text(encoding="utf-8").splitlines() if line] if checkpoint.exists() else []
    if any(row.get("config_sha256") != config_hash for row in rows):
        raise ValueError("checkpoint configuration differs; choose a new output path")
    done = {(row["id"], row["condition"]) for row in rows}
    if len(done) != len(rows):
        raise ValueError("checkpoint contains duplicate case/condition records")

    for item in prepared:
        case = item["case"]
        for condition in CONDITIONS:
            if (case["id"], condition) in done:
                continue
            context_data = item["conditions"][condition]
            context = context_data["context"]
            prompt = prompt_for(case["question"], context)
            result = (None if args.prepare_only else call_model(args.endpoint, prompt, args.max_tokens, args.timeout))
            row = {
                "id": case["id"], "kind": case["kind"], "difficulty": case["difficulty"],
                "condition": condition, "question": case["question"],
                "gold_source": case.get("gold_source"), "gold_target": case.get("target_name"),
                "context": context, "context_sha256": hashlib.sha256(context.encode("utf-8")).hexdigest(),
                "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                "retrieval_ms": context_data["retrieval_ms"],
                "evidence_hit": context_data.get("evidence_hit"),
                "graph_section_present": context_data.get("graph_section_present"),
                "answer": result["answer"] if result else None,
                "finish_reason": result["finish_reason"] if result else None,
                "error": result["error"] if result else None,
                "generation_ms": result["latency_ms"] if result else None,
                "prompt_tokens": result["usage"].get("prompt_tokens") if result else None,
                "completion_tokens": result["usage"].get("completion_tokens") if result else None,
                "literal_task_pass": bool(result and result["error"] is None
                                          and result["finish_reason"] == "stop"
                                          and literal_pass(result["answer"], case)),
                "config_sha256": config_hash,
            }
            with checkpoint.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            rows.append(row)
            print(f"{case['id']} {condition}: {result['finish_reason'] or result['error'] if result else 'prepared'}", flush=True)

    ordered = {(case["id"], condition): index for index, case in enumerate(cases) for condition in CONDITIONS}
    rows.sort(key=lambda row: ordered[(row["id"], row["condition"])])
    output = {
        "schema_version": "1.0",
        "evaluation_type": "application_rag_graph_paired_generation_preparation" if args.prepare_only else "application_rag_graph_paired_generation",
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "hostname": platform.node(), "architecture": platform.machine(),
        "knowledge_base_directory": str(kb_dir),
        "configuration": config, "config_sha256": config_hash,
        "conditions": {
            "no_retrieval": "Question with no project context",
            "rag_only": "KnowledgeBase.get_context_string(include_graph=False)",
        "rag_plus_graph": "KnowledgeBase.get_context_string(include_graph=True)" if graph_path.is_file() else "No application graph file is present; output is document-only and must not be interpreted as a graph-enabled condition",
        },
        "summary": summarize(rows, cases) if not args.prepare_only else None,
        "rows": rows,
        "limitations": [
            "Synthetic project-derived questions and gold keys; literal pass is not clinical accuracy.",
            "Graph questions are selected from the same application graph used for retrieval when a graph file is supplied.",
            "This direct KnowledgeBase plus HTTP model test does not measure the full ROS application or network handoff.",
            "Generation timing excludes index construction; retrieval and generation timings are recorded separately.",
        ],
    }
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"evaluation_type": output["evaluation_type"], "summary": output["summary"]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
