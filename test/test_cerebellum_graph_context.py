"""Verify bundled graph evidence reaches the cerebellum model prompt."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE = Path(__file__).resolve().parents[1] / "src" / "med_agent"
sys.path.insert(0, str(PACKAGE))
from utils.cerebellum import Cerebellum, FastLoopResult
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.rag.knowledge_base import KnowledgeBase


class FakeAgent:
    def get_system_prompt(self):
        return "请依据证据回答"

    def _build_context(self, user_text):
        return ""


class CerebellumGraphContextTest(unittest.TestCase):
    def test_graph_evidence_is_in_prompt_only_when_enabled(self):
        with tempfile.TemporaryDirectory(prefix="medagent_graph_prompt_") as temporary:
            root = Path(temporary)
            documents = root / "knowledge_base"
            shutil.copytree(PACKAGE / "knowledge_base", documents)
            kb = KnowledgeBase(str(documents), str(root / "index"), backend="lexical", top_k=2)
            kb.build()
            loop = Cerebellum(
                agent_core=FakeAgent(), cerebrum=None, router=None, privacy=None,
                state_sync=EdgeCloudStateSync(str(root / "runtime")),
                edge_controller=None, knowledge_base=kb,
            )
            fast = FastLoopResult(handled=False, intent="general_chat", agent_result={})
            question = "项目知识库中，高血压的常见症状有哪些？"

            try:
                prompt, context, sources, confidence = loop._build_context(
                    question, fast, {"graph_enabled": True, "rag_top_k": 2}
                )
                self.assertIn("[知识图谱扩展]", context)
                self.assertIn("头痛", context)
                self.assertIn(context, prompt)
                self.assertGreater(confidence["matched_entities"], 0)
                self.assertTrue(sources)

                disabled_prompt, disabled_context, disabled_sources, _ = loop._build_context(
                    question, fast, {"graph_enabled": False, "rag_top_k": 2}
                )
                self.assertNotIn("[知识图谱扩展]", disabled_prompt)
                self.assertIn("知识库信息：", disabled_prompt)
                self.assertTrue(disabled_context)
                self.assertTrue(disabled_sources)

                no_rag_prompt, no_rag_context, no_rag_sources, _ = loop._build_context(
                    question, fast, {"graph_enabled": True, "rag_top_k": 0}
                )
                self.assertEqual(no_rag_prompt, "请依据证据回答")
                self.assertEqual(no_rag_context, "")
                self.assertEqual(no_rag_sources, [])
            finally:
                if kb._knowledge_graph is not None and kb._knowledge_graph._conn is not None:
                    kb._knowledge_graph._conn.close()


if __name__ == "__main__":
    unittest.main()
