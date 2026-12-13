"""Record source-specific retrieval scores for one packaged-KB question."""

import json
from pathlib import Path
import tempfile

from ament_index_python.packages import get_package_share_directory

from utils.rag.knowledge_base import KnowledgeBase


QUESTION = "高血压患者通常有哪些症状？"


def main():
    kb_dir = Path(get_package_share_directory("med_agent")) / "knowledge_base"
    with tempfile.TemporaryDirectory(prefix="med-agent-rag-probe-") as temp:
        kb = KnowledgeBase(str(kb_dir), temp, top_k=2)
        kb.build()
        vector = kb._milvus_retriever.search(QUESTION, top_k=2) if kb._milvus_retriever else []
        lexical = kb._lexical_retriever.search(QUESTION, top_k=2)
        kb.search(QUESTION, top_k=2, include_graph=True)
        result = {
            "device": "192.168.0.100",
            "question": QUESTION,
            "vector_cosine_scores": [round(x["distance"], 4) for x in vector],
            "lexical_inverse_scores": [round(x["distance"], 4) for x in lexical],
            "fused_sources": [x.get("fusion_sources") for x in kb._last_search_results],
            "confidence": kb.calculate_confidence(QUESTION),
        }
        Path(__file__).with_name("jetson_rag_confidence_result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("RAG_CONFIDENCE_RESULT=" + json.dumps(result, ensure_ascii=True))
        if not (vector and lexical):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
