"""An OTA graph must be traceable to the documents it is served with."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent" / "scripts"))

from build_document_topic_graph import build_graph
from utils.rag.knowledge_base import KnowledgeBase
from utils.rag.knowledge_graph import MedicalKnowledgeGraph


class ActiveGraphProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.documents = self.root / "documents"
        self.documents.mkdir()
        (self.root / "metadata.yaml").write_text("version: test\n", encoding="utf-8")
        self.source = self.documents / "who.md"
        self.source.write_text("# WHO\n- 高血压是重要的慢病管理主题。\n", encoding="utf-8")
        self.graph_path = self.documents / "medical_graph.json"
        self.kb = KnowledgeBase(str(self.documents), str(self.root / "index"))

    def _write_graph(self, graph):
        self.graph_path.write_text(json.dumps(graph, ensure_ascii=False), encoding="utf-8")

    def test_graph_cites_current_document_and_query_exposes_source(self):
        graph = build_graph(self.documents)
        self._write_graph(graph)
        self.kb._validate_active_graph_provenance(str(self.graph_path))
        loaded = MedicalKnowledgeGraph(str(self.documents), cache_dir=str(self.root / "index"))
        loaded.load()
        self.addCleanup(loaded.close)
        answer = loaded.search("高血压")
        self.assertIn("who.md", answer)
        self.assertIn("高血压是重要的慢病管理主题", answer)

    def test_changed_document_rejects_stale_graph(self):
        self._write_graph(build_graph(self.documents))
        self.source.write_text("# WHO\n- 内容已更新。\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            self.kb._validate_active_graph_provenance(str(self.graph_path))

    def test_legacy_graph_without_relation_sources_is_rejected(self):
        self._write_graph({"entities": {}, "relations": [{"source": "a", "target": "b"}]})
        with self.assertRaisesRegex(ValueError, "relation-level"):
            self.kb._validate_active_graph_provenance(str(self.graph_path))

    def test_source_path_cannot_escape_package(self):
        graph = build_graph(self.documents)
        graph["relations"][0]["source_document"] = "../outside.md"
        self._write_graph(graph)
        with self.assertRaisesRegex(ValueError, "escapes"):
            self.kb._validate_active_graph_provenance(str(self.graph_path))

    def test_document_mention_does_not_count_as_independent_confidence(self):
        self.kb._initialized = True
        self.kb._last_graph_results = [{"id": "topic_hypertension"}]
        self.kb._last_search_results = [{"retrieval_source": "graph", "distance": 0.0}]
        self.kb._graph_derived_from_documents = True
        confidence = self.kb.calculate_confidence("高血压")
        self.assertEqual(confidence["graph_score"], 0.0)
        self.assertEqual(confidence["confidence_score"], 0.0)


if __name__ == "__main__":
    unittest.main()
