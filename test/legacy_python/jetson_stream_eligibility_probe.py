"""Measure retrieval confidence for representative packaged-KB questions."""

import json
from pathlib import Path
import tempfile

from ament_index_python.packages import get_package_share_directory

from utils.rag.knowledge_base import KnowledgeBase


QUERIES = [
    "高血压患者通常有哪些症状？",
    "高血压怎么测量血压？",
    "成年人每天建议睡几个小时？",
    "老人每天应该怎么运动？",
    "高血压是指血液在血管中流动时对血管壁造成的压力持续高于正常水平。",
    "睡眠卫生指南：成年人18到64岁建议睡眠7到9小时。",
]


def main():
    kb_dir = Path(get_package_share_directory("med_agent")) / "knowledge_base"
    with tempfile.TemporaryDirectory(prefix="med-agent-stream-confidence-") as temp:
        kb = KnowledgeBase(str(kb_dir), temp, top_k=2)
        kb.build()
        rows = []
        for query in QUERIES:
            hits = kb.search(query, top_k=2, include_graph=True)
            rows.append({
                "query": query,
                "confidence": kb.calculate_confidence(query),
                "fused_sources": [hit.get("fusion_sources", []) for hit in hits],
            })
        result = {
            "device": "192.168.0.100",
            "test": "packaged-KB stream eligibility probe",
            "high_threshold": 0.7,
            "queries": rows,
            "scope": "Retrieval confidence only; no model generation or speech measured",
        }
        Path(__file__).with_name("jetson_stream_eligibility_result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("STREAM_ELIGIBILITY_RESULT=" + json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
