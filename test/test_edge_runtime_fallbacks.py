"""Regression checks for edge runtime behavior without optional packages."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'med_agent'))
from unittest.mock import patch

from utils.edge_adaptive import SystemResourceMonitor
from utils.rag.knowledge_base import KnowledgeBase
from utils.rag.knowledge_base import LexicalRetriever, MilvusLiteRetriever


class EdgeRuntimeFallbackTests(unittest.TestCase):
    def test_graph_cache_is_outside_knowledge_source(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "documents"
            index = Path(root) / "index"
            source.mkdir()
            (source / "medical_graph.json").write_text(
                json.dumps({
                    "entities": {"d1": {"id": "d1", "name": "高血压", "type": "disease"}},
                    "relations": [],
                }, ensure_ascii=False), encoding="utf-8")
            kb = KnowledgeBase(str(source), str(index), backend="lexical")
            kb.init()
            self.assertIsNotNone(kb._knowledge_graph)
            self.assertTrue((index / "kg_cache.sqlite").is_file())
            self.assertFalse((source / "kg_cache.sqlite").exists())
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertIsInstance(pool.submit(kb._knowledge_graph.search, "高血压").result(), str)
            kb._knowledge_graph.close()

    def test_graph_json_is_not_indexed_as_document(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "documents"
            index = Path(root) / "index"
            source.mkdir()
            (source / "guide.md").write_text("高血压的生活方式管理。", encoding="utf-8")
            (source / "medical_graph.json").write_text(
                json.dumps({"entities": {"d1": {"name": "高血压", "type": "disease"}}},
                           ensure_ascii=False), encoding="utf-8")
            kb = KnowledgeBase(str(source), str(index), backend="lexical")
            kb.init()
            kb.build()
            self.assertEqual(len(kb._lexical_retriever.records), 1)
            self.assertEqual(kb._lexical_retriever.records[0]["metadata"]["filename"], "guide")
            kb._knowledge_graph.close()

    def test_legacy_graph_json_cannot_rank_as_document(self):
        with tempfile.TemporaryDirectory() as root:
            retriever = LexicalRetriever(str(Path(root) / "legacy.json"))
            retriever.records = [
                {"content": "高血压 高血压 高血压", "tokens": ["高血压"] * 3,
                 "metadata": {"source": "/old/documents/medical_graph.json"}},
                {"content": "高血压管理", "tokens": ["高血压"],
                 "metadata": {"source": "/old/documents/guide.md", "filename": "guide"}},
            ]
            retriever._loaded = True
            results = retriever.search("高血压", top_k=1)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["metadata"]["filename"], "guide")

    def test_milvus_legacy_graph_json_is_filtered_before_top_k(self):
        try:
            import pymilvus  # noqa: F401
        except ImportError:
            self.skipTest("pymilvus is not installed")
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "documents"
            index = Path(root) / "index"
            source.mkdir()
            (source / "guide.md").write_text("高血压生活方式管理。", encoding="utf-8")
            kb = KnowledgeBase(str(source), str(index), backend="milvus_lite")
            kb.init()
            kb.build()
            legacy = [
                {"content": f"高血压高血压高血压 图谱数据 {i}",
                 "metadata": {"source": str(source / "medical_graph.json"),
                              "filename": "", "category": "documents"}}
                for i in range(5)
            ]
            kb._milvus_retriever.build(legacy)
            results = kb._milvus_retriever.search("高血压", top_k=1)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["metadata"]["filename"], "guide")

    def test_milvus_search_expands_past_many_legacy_graph_hits(self):
        with tempfile.TemporaryDirectory() as root:
            retriever = MilvusLiteRetriever(root)
            retriever._loaded = True
            retriever._known_ids = set(range(101))
            graph_hit = {"entity": {"content": "高血压", "source": "/old/medical_graph.json"}}
            guide_hit = {"entity": {"content": "高血压管理", "source": "/old/guide.md",
                                     "filename": "guide"}}

            class FakeClient:
                limits = []

                def search(self, *, limit, **kwargs):
                    self.limits.append(limit)
                    return [[*([graph_hit] * 100), guide_hit][:limit]]

            retriever._client = FakeClient()
            results = retriever.search("高血压", top_k=1)
            self.assertEqual(retriever._client.limits, [100, 101])
            self.assertEqual(results[0]["metadata"]["filename"], "guide")

    def test_graph_reload_drops_entity_and_relation_caches(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "documents"
            index = Path(root) / "index"
            source.mkdir()
            graph = source / "medical_graph.json"
            graph.write_text(json.dumps({
                "entities": {"d1": {"name": "高血压", "type": "disease"}},
                "relations": [],
            }, ensure_ascii=False), encoding="utf-8")
            from utils.rag.knowledge_graph import MedicalKnowledgeGraph
            kg = MedicalKnowledgeGraph(str(source), cache_dir=str(index))
            kg.load()
            self.assertEqual(kg._extract_entities("高血压")[0]["id"], "d1")
            kg.close()
            graph.write_text(json.dumps({
                "entities": {"d2": {"name": "糖尿病", "type": "disease"}},
                "relations": [],
            }, ensure_ascii=False), encoding="utf-8")
            kg.load()
            self.assertEqual(kg._extract_entities("糖尿病")[0]["id"], "d2")
            self.assertEqual(kg._extract_entities("高血压"), [])
            kg.close()

    def test_missing_graph_is_not_reported_as_initialized(self):
        with tempfile.TemporaryDirectory() as root:
            kb = KnowledgeBase(str(Path(root) / "documents"),
                               str(Path(root) / "index"), backend="lexical")
            kb.init()
            self.assertIsNone(kb._knowledge_graph)

    def test_linux_memory_fallback_updates_resource_state(self):
        monitor = SystemResourceMonitor()
        with patch("utils.edge_adaptive.psutil", None), \
             patch.object(SystemResourceMonitor, "_read_linux_memory", return_value=(30.0, 4096.0)), \
             patch.object(SystemResourceMonitor, "_read_jetson_gpu_mem_mb", return_value=0.0):
            monitor._check_resources()
        self.assertEqual(monitor.get_memory_available_mb(), 4096.0)
        self.assertEqual(monitor.get_resource_level(), "normal")


if __name__ == "__main__":
    unittest.main()
