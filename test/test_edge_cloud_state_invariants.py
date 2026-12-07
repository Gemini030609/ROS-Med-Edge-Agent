"""Regression checks for lease exclusivity and verified continuation."""

from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.privacy_barrier import PrivacyBarrier


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class StateSyncInvariantsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.sync = EdgeCloudStateSync(self.temp.name, lease_ttl_sec=5)
        self.task_id = self.sync.begin_task("总结记录", "health_report", {"target": "cloud"})
        self.sync.append_partial("已有内容", who="cloud")

    def test_bad_chunk_hash_does_not_change_live_or_recovered_state(self) -> None:
        before = self.sync.replay_partial_log()
        before_vector = self.sync.get_public_status()["vector"]
        next_vector = dict(before_vector)
        next_vector["cloud"] += 1
        result = self.sync.merge_remote_delta({
            "task_id": self.task_id,
            "vector": next_vector,
            "partial_chunks": [{
                "who": "cloud", "seq": next_vector, "text": "篡改"
            }],
            "partial_hash": "deadbeefdeadbeef",
        })
        self.assertEqual(result["reason"], "hash_mismatch_after_replay")
        self.assertEqual(self.sync.replay_partial_log(), before)
        self.assertEqual(self.sync.get_public_status()["vector"], before_vector)
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.replay_partial_log(), before)

    def test_semantic_checkpoint_tracks_tool_progress_across_restart(self) -> None:
        runtime = Path(self.temp.name) / "semantic-checkpoint"
        sync = EdgeCloudStateSync(str(runtime))
        task_id = sync.begin_task(
            "请总结血压140/90并给我提醒", "health_report", {"target": "local"},
            plan_steps=["读取记录", "生成摘要"],
        )
        sync.mark_step(0, "done", "已读取记录")

        live_task = sync._state["active_task"]
        self.assertEqual(live_task["semantic_checkpoint"]["tool_summary"], "工具进度 1/2")
        self.assertIn("血压趋势:偏高", live_task["semantic_checkpoint"]["entities_generalized"])

        recovered = EdgeCloudStateSync(str(runtime))
        recovered_task = recovered._state["active_task"]
        self.assertEqual(recovered_task["task_id"], task_id)
        self.assertEqual(recovered_task["semantic_checkpoint"]["tool_summary"], "工具进度 1/2")
        self.assertIn("工具进度 1/2", recovered.resume_prompt_suffix())

    def test_semantic_checkpoint_rebuilds_from_wal_after_snapshot_failure(self) -> None:
        runtime = Path(self.temp.name) / "semantic-wal"
        sync = EdgeCloudStateSync(str(runtime))
        sync.begin_task("请总结血压140/90", "health_report", {"target": "local"},
                        plan_steps=["读取记录", "生成摘要"])
        with patch.object(sync, "save", return_value=False):
            sync.mark_step(0, "done", "已读取记录")
            sync.append_partial("已取得用户提供的测量记录。", who="edge")
        recovered = EdgeCloudStateSync(str(runtime))
        semantic = recovered._state["active_task"]["semantic_checkpoint"]
        self.assertEqual(semantic["tool_summary"], "工具进度 1/2")
        self.assertIn("已取得用户提供的测量记录", semantic["partial_summary"])
        self.assertIsNone(recovered.get_public_status()["wal_replay_error"])

    def test_chunk_requires_hash_and_valid_chunk_can_merge_once(self) -> None:
        next_vector = dict(self.sync.get_public_status()["vector"])
        next_vector["cloud"] += 1
        chunk = {"who": "cloud", "seq": next_vector, "text": "续写"}
        self.assertEqual(self.sync.merge_remote_delta({
            "task_id": self.task_id, "partial_chunks": [chunk]
        })["reason"], "missing_hash")
        self.assertEqual(self.sync.replay_partial_log(), "已有内容")
        delta = {
            "task_id": self.task_id,
            "vector": next_vector,
            "partial_chunks": [chunk],
            "partial_hash": text_hash("已有内容续写"),
        }
        self.assertTrue(self.sync.merge_remote_delta(delta)["merged"])
        self.assertEqual(self.sync.replay_partial_log(), "已有内容续写")
        self.assertTrue(self.sync.merge_remote_delta(delta)["merged"])
        self.assertEqual(self.sync.replay_partial_log(), "已有内容续写")

    def test_stale_chunk_cannot_prepend_new_text(self) -> None:
        stale = {"who": "cloud", "seq": {"edge": 0, "cloud": 1}, "text": "过期"}
        result = self.sync.merge_remote_delta({
            "task_id": self.task_id,
            "partial_chunks": [stale],
            "partial_hash": text_hash("过期已有内容"),
        })
        self.assertEqual(result["reason"], "stale_chunk")
        self.assertEqual(self.sync.replay_partial_log(), "已有内容")

    def test_remote_full_text_must_extend_local_prefix(self) -> None:
        divergent = "另一段更长的文本"
        result = self.sync.merge_remote_delta({
            "task_id": self.task_id,
            "vector": {"edge": 2, "cloud": 99},
            "partial_response": divergent,
            "partial_len": len(divergent),
            "partial_hash": text_hash(divergent),
        })
        self.assertEqual(result["reason"], "prefix_mismatch")
        self.assertEqual(self.sync.replay_partial_log(), "已有内容")

    def test_live_lease_requires_explicit_handoff(self) -> None:
        self.assertFalse(self.sync.acquire_lease("edge"))
        self.assertEqual(self.sync.get_public_status()["lease_holder"], "cloud")
        with self.assertRaises(PermissionError):
            self.sync.append_partial("越权内容", who="edge")
        self.assertEqual(self.sync.replay_partial_log(), "已有内容")
        self.sync.switch_target("local", "network_failed")
        self.assertEqual(self.sync.get_public_status()["lease_holder"], "edge")
        self.assertTrue(self.sync.acquire_lease("edge"))
        self.assertFalse(self.sync.acquire_lease("cloud"))
        with self.assertRaises(PermissionError):
            self.sync.append_partial("越权内容", who="cloud")

    def test_cloud_packet_sanitizes_nested_state(self) -> None:
        sensitive = "我叫张三，手机号13812345678，血糖6.2mmol"
        self.sync.append_partial(sensitive, who="cloud")
        self.sync._state["conversation"] = [{"role": "user", "content": sensitive}]
        barrier = PrivacyBarrier()
        packet = self.sync.snapshot_for_cloud(
            sanitized_user="请总结", sanitized_context="背景", sanitize_text=lambda text: barrier.sanitize(text).text
        )
        import json
        serialized = json.dumps(packet, ensure_ascii=False)
        for secret in ("张三", "13812345678", "6.2mmol"):
            self.assertNotIn(secret, serialized)
        self.assertEqual(packet["partial_hash"], text_hash(barrier.sanitize(self.sync.replay_partial_log()).text))
        self.assertEqual(packet["partial_len"], len(barrier.sanitize(self.sync.replay_partial_log()).text))

    def test_sanitized_projection_merges_suffix_once_without_exposing_raw_prefix(self) -> None:
        sensitive = "我叫张三，手机号13812345678，血糖6.2mmol"
        self.sync.append_partial(sensitive, who="cloud")
        raw = self.sync.replay_partial_log()
        barrier = PrivacyBarrier()
        packet = self.sync.snapshot_for_cloud(
            sanitized_user="请总结", sanitized_context="背景",
            sanitize_text=lambda text: barrier.sanitize(text).text,
        )
        self.assertNotIn("13812345678", str(packet))
        self.assertNotEqual(packet["partial_hash"], text_hash(raw))
        next_vector = dict(packet["vector"])
        next_vector["cloud"] += 1
        delta = {
            "task_id": self.task_id,
            "projection_id": packet["projection_id"],
            "continuation": "，建议复测。",
            "continuation_hash": text_hash("，建议复测。"),
            "vector": next_vector,
        }
        self.assertEqual(self.sync.merge_remote_delta(delta)["reason"], "projection_continuation")
        self.assertEqual(self.sync.replay_partial_log(), raw + "，建议复测。")
        self.assertEqual(self.sync.merge_remote_delta(delta)["reason"], "already_merged")
        self.assertEqual(self.sync.replay_partial_log(), raw + "，建议复测。")
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.replay_partial_log(), raw + "，建议复测。")

    def test_projection_rejects_bad_hash_stale_vector_and_late_cloud(self) -> None:
        barrier = PrivacyBarrier()
        packet = self.sync.snapshot_for_cloud(
            sanitized_user="请总结", sanitized_context="背景",
            sanitize_text=lambda text: barrier.sanitize(text).text,
        )
        delta = {
            "task_id": self.task_id,
            "projection_id": packet["projection_id"],
            "continuation": "新的内容",
            "continuation_hash": "deadbeefdeadbeef",
            "vector": dict(packet["vector"]),
        }
        self.assertEqual(self.sync.merge_remote_delta(delta)["reason"], "continuation_hash_mismatch")
        delta["continuation_hash"] = text_hash(delta["continuation"])
        self.assertEqual(self.sync.merge_remote_delta(delta)["reason"], "stale_projection_vector")
        delta["vector"]["cloud"] += 1
        self.sync.compensate_handoff("network_failed")
        self.assertEqual(self.sync.merge_remote_delta(delta)["reason"], "cloud_lease_released")
        self.assertEqual(self.sync.replay_partial_log(), "已有内容")

    def test_projection_blocks_legacy_content_delta(self) -> None:
        barrier = PrivacyBarrier()
        self.sync.snapshot_for_cloud(
            sanitized_user="请总结", sanitized_context="背景",
            sanitize_text=lambda text: barrier.sanitize(text).text,
        )
        legacy_text = "已有内容绕过锚点"
        result = self.sync.merge_remote_delta({
            "task_id": self.task_id,
            "vector": {"edge": 99, "cloud": 99},
            "partial_response": legacy_text,
            "partial_len": len(legacy_text),
            "partial_hash": text_hash(legacy_text),
        })
        self.assertEqual(result["reason"], "projection_required")
        self.assertEqual(self.sync.replay_partial_log(), "已有内容")

    def test_cloud_packet_sanitizes_across_stream_chunks_and_tail_boundary(self) -> None:
        self.sync.append_partial("A" * 597 + "手机号138", who="cloud")
        self.sync.append_partial("12345678", who="cloud")
        barrier = PrivacyBarrier()
        packet = self.sync.snapshot_for_cloud(
            sanitized_user="请总结", sanitized_context="背景",
            sanitize_text=lambda text: barrier.sanitize(text).text,
        )
        self.assertNotIn("13812345678", str(packet))
        self.assertNotIn("partial_chunks", packet)
        self.assertNotIn("partial_log_tail", packet)
        self.assertEqual(packet["partial_response"], barrier.sanitize(self.sync.replay_partial_log()).text[-600:])


if __name__ == "__main__":
    unittest.main()
