"""Check graph fusion against the Jetson application's active knowledge base."""

import hashlib
import json
from pathlib import Path
import tempfile

from utils.rag.knowledge_base import KnowledgeBase


ACTIVE_DOCUMENTS = Path.home() / ".ros/med_agent_runtime/rag_active/documents"
QUERY = "高血压常见症状和治疗药物"


def main():
    graph_path = ACTIVE_DOCUMENTS / "medical_graph.json"
    if not graph_path.is_file():
        raise RuntimeError(f"Active knowledge graph missing: {graph_path}")

    with tempfile.TemporaryDirectory(prefix="med_agent_active_rag_probe_") as index_dir:
        kb = KnowledgeBase(str(ACTIVE_DOCUMENTS), index_dir, backend="auto", top_k=3)
        kb.init()
        kb.build()
        document_context = kb.get_context_string(QUERY, top_k=3, include_graph=False)
        document_sources = kb.get_sources(QUERY, include_graph=False)
        document_confidence = kb.calculate_confidence(QUERY, include_graph=False)
        graph_context = kb.get_context_string(QUERY, top_k=3, include_graph=True)
        graph_sources = kb.get_sources(QUERY, include_graph=True)
        graph_confidence = kb.calculate_confidence(QUERY, include_graph=True)
        graph = getattr(kb, "_knowledge_graph", None)
        if graph is not None and getattr(graph, "_conn", None) is not None:
            graph._conn.close()

    marker = "[知识图谱扩展]"
    graph_data = json.loads(graph_path.read_text(encoding="utf-8"))
    cited_paths = sorted({item["source_document"] for item in graph_data["relations"]})
    cited_sample = cited_paths[:5]
    result = {
        "device": "192.168.0.100",
        "active_documents": str(ACTIVE_DOCUMENTS),
        "graph_sha256": hashlib.sha256(graph_path.read_bytes()).hexdigest(),
        "query": QUERY,
        "document_context_has_graph": marker in document_context,
        "document_source_types": [item.get("type") for item in document_sources],
        "graph_context_has_graph": marker in graph_context,
        "graph_source_types": [item.get("type") for item in graph_sources],
        "graph_context_chars": len(graph_context),
        "document_confidence": document_confidence,
        "graph_confidence": graph_confidence,
        "graph_provenance_schema": graph_data.get("provenance_schema"),
        "graph_entities": len(graph_data.get("entities", {})),
        "graph_relations": len(graph_data.get("relations", [])),
        "cited_documents": len(cited_paths),
        "cited_document_sample": cited_sample,
        "context_has_cited_source": any(path in graph_context for path in cited_paths),
        "passed": marker not in document_context and marker in graph_context
                  and "graph" not in [item.get("type") for item in document_sources]
                  and "graph" in [item.get("type") for item in graph_sources]
                  and graph_data.get("provenance_schema") == 1
                  and graph_confidence.get("graph_score") == 0.0
                  and any(path in graph_context for path in cited_paths),
        "scope": "Active KB application retrieval path; no model-answer or clinical accuracy scoring",
    }
    output = Path(__file__).with_name("jetson_active_rag_graph_probe_current.json")
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
