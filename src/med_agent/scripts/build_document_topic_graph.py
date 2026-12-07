"""Build a provenance-bound topic graph from an active document package.

Edges mean only that the cited document mentions the topic. They do not
assert a symptom, treatment, contraindication, or causal relationship.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re


TOPICS = {
    "高血压": ("hypertension", "high blood pressure", "高血压"),
    "糖尿病": ("diabetes", "糖尿病"),
    "脑卒中": ("stroke", "脑卒中", "中风"),
    "癌症": ("cancer", "癌症"),
    "慢阻肺": ("copd", "chronic obstructive pulmonary", "慢阻肺"),
    "心血管疾病": ("cardiovascular", "心血管"),
    "痤疮": ("acne", "痤疮"),
    "肥胖": ("obesity", "肥胖"),
}


def build_graph(documents_dir: Path) -> dict:
    entities = {}
    relations = []
    for path in sorted(documents_dir.rglob("*.md")):
        relative = path.relative_to(documents_dir).as_posix()
        content = path.read_text(encoding="utf-8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines = [line.strip() for line in content.splitlines() if line.strip()]
        for topic, terms in TOPICS.items():
            evidence = next((line for line in lines
                             if any(re.search(re.escape(term), line, re.I)
                                    for term in terms)), None)
            if evidence is None:
                continue
            topic_id = "topic_" + hashlib.sha256(topic.encode("utf-8")).hexdigest()[:12]
            doc_id = "doc_" + hashlib.sha256(relative.encode("utf-8")).hexdigest()[:12]
            entities[topic_id] = {
                "id": topic_id, "name": topic, "type": "disease",
                "description": "活动文档中的检索主题；关系仅表示文档提及。",
            }
            entities[doc_id] = {
                "id": doc_id, "name": path.stem, "type": "document",
                "description": f"来源：{relative}\n原文：{evidence}",
                "source_document": relative, "source_sha256": digest,
            }
            relations.append({
                "source": topic_id, "target": doc_id, "type": "文档提及",
                "source_document": relative, "source_sha256": digest,
                "evidence_quote": evidence,
            })
    return {"provenance_schema": 1, "entities": entities, "relations": relations}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("documents", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    graph = build_graph(args.documents)
    if not graph["relations"]:
        parser.error("no cited topic relations found")
    args.output.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    print(json.dumps({"entities": len(graph["entities"]),
                      "relations": len(graph["relations"]),
                      "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
