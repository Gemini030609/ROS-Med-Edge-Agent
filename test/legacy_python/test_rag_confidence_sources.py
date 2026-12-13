"""Retrieval confidence must respect each backend's score semantics."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.rag.knowledge_base import KnowledgeBase


class SourceConfidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.kb = KnowledgeBase(self.temp.name, self.temp.name)
        self.kb._initialized = True

    def test_cosine_similarity_increases_confidence(self):
        self.kb._last_search_results = [{"retrieval_source": "milvus", "distance": 0.2}]
        low = self.kb.calculate_confidence("question")
        self.kb._last_search_results = [{"retrieval_source": "milvus", "distance": 0.8}]
        high = self.kb.calculate_confidence("question")
        self.assertLess(low["confidence_score"], high["confidence_score"])
        self.assertEqual(high["vector_score"], 0.8)

    def test_graph_hit_does_not_create_lexical_score(self):
        self.kb._last_search_results = [{"retrieval_source": "graph", "distance": 0.0}]
        self.kb._last_graph_results = [{"id": "hypertension"}]
        result = self.kb.calculate_confidence("question")
        self.assertEqual(result["lexical_score"], 0.0)
        self.assertEqual(result["active_sources"], 1)

    def test_multiple_documents_do_not_dilute_best_source(self):
        self.kb._last_search_results = [
            {"retrieval_source": "milvus", "distance": 0.8},
            {"retrieval_source": "milvus", "distance": 0.1},
        ]
        result = self.kb.calculate_confidence("question")
        self.assertEqual(result["vector_score"], 0.8)

    def test_fusion_retains_scores_for_each_backend(self):
        vector = {"content": "same", "distance": 0.8, "metadata": {}}
        lexical = {"content": "same", "distance": 1.0, "metadata": {}}
        fused = self.kb._fuse_with_rrf([vector], [lexical], [], 1)
        self.assertEqual(fused[0]["source_scores"], {"milvus": 0.8, "lexical": 0.5})

    def test_truncated_lexical_hit_still_contributes_source_confidence(self):
        self.kb._milvus_retriever = None
        self.kb._lexical_retriever.search = lambda query, top_k: [
            {"content": "lexical", "distance": 1.0, "metadata": {}}]
        self.kb._knowledge_graph = None
        self.kb.search("question", top_k=0, include_graph=False)
        confidence = self.kb.calculate_confidence("question", include_graph=False)
        self.assertEqual(confidence["lexical_score"], 0.5)
        self.assertEqual(confidence["retrieved_docs"], 0)

    def test_fusion_bonus_affects_ranking(self):
        vector = [{"content": "vector", "distance": 0.8, "metadata": {}},
                  {"content": "shared", "distance": 0.7, "metadata": {}}]
        lexical = [{"content": "lexical", "distance": 1.0, "metadata": {}},
                   {"content": "shared", "distance": 1.0, "metadata": {}}]
        fused = self.kb._fuse_with_rrf(vector, lexical, [], 1)
        self.assertEqual(fused[0]["content"], "shared")
        self.assertEqual(fused[0]["fusion_sources"], ["milvus", "lexical"])
        self.assertAlmostEqual(fused[0]["fusion_score"],
                               1.1 * (1 / 62 + 0.8 / 62))

    def test_confidence_refreshes_for_new_query(self):
        self.kb._milvus_retriever = None
        self.kb._lexical_retriever.search = lambda query, top_k: ([
            {"content": "one", "distance": 1.0, "metadata": {}}]
            if query == "one" else [])
        self.kb.search("one", include_graph=False)
        self.assertEqual(self.kb.calculate_confidence("one", include_graph=False)["lexical_score"], 0.5)
        self.assertEqual(self.kb.calculate_confidence("two", include_graph=False)["lexical_score"], 0.0)


if __name__ == "__main__":
    unittest.main()
