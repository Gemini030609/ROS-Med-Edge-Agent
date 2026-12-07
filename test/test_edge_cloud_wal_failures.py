"""Fault injection for task creation and streaming WAL durability."""

from __future__ import annotations

import builtins
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))
from utils.edge_cloud_state import EdgeCloudStateSync


class WalFailureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def test_begin_recovers_when_first_snapshot_fails(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            task_id = sync.begin_task("请总结", "health_report", {"target": "local"})
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.get_public_status()["task_id"], task_id)
        self.assertEqual(recovered._state["active_task"]["user_text"], "请总结")

    def test_new_begin_replaces_old_task_in_snapshot(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        old_id = sync.begin_task("旧任务", "old", {"target": "local"})
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            new_id = sync.begin_task("新任务", "new", {"target": "cloud"})
        self.assertNotEqual(old_id, new_id)
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.get_public_status()["task_id"], new_id)
        self.assertEqual(recovered._state["active_task"]["user_text"], "新任务")
        self.assertEqual(recovered.get_public_status()["lease_holder"], "cloud")

    def test_failed_partial_wal_does_not_commit_in_memory(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        before = dict(sync.get_public_status()["vector"])
        original_open = builtins.open

        def fail_wal(path, mode="r", *args, **kwargs):
            if str(path) == sync.wal_path and mode == "a":
                raise OSError("WAL unavailable")
            return original_open(path, mode, *args, **kwargs)

        with patch("builtins.open", side_effect=fail_wal):
            with self.assertRaises(OSError):
                sync.append_partial("未提交片段", who="edge")
        self.assertEqual(sync.replay_partial_log(), "")
        self.assertEqual(sync.get_public_status()["vector"], before)
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.replay_partial_log(), "")

    def test_fsync_failure_after_wal_write_blocks_further_commits(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("summarize", "health_report", {"target": "local"})
        before_vector = dict(sync.get_public_status()["vector"])
        before_wal = Path(sync.wal_path).read_bytes()

        with patch("utils.edge_cloud_state.os.fsync", side_effect=OSError("sync failed")):
            with self.assertRaises(OSError):
                sync.append_partial("written-before-fsync", who="edge")

        written_wal = Path(sync.wal_path).read_bytes()
        self.assertGreater(len(written_wal), len(before_wal))
        self.assertEqual(sync.replay_partial_log(), "")
        self.assertEqual(sync.get_public_status()["vector"], before_vector)
        self.assertIn("outcome uncertain", sync.get_public_status()["wal_replay_error"])
        with self.assertRaises(RuntimeError):
            sync.append_partial("must-not-append", who="edge")
        with self.assertRaises(RuntimeError):
            sync.load()
        sync._compact_wal()
        self.assertEqual(Path(sync.wal_path).read_bytes(), written_wal)

        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.replay_partial_log(), "written-before-fsync")

    def test_torn_wal_tail_preserves_prior_event_and_blocks_writes(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("summarize", "health_report", {"target": "local"})
        sync.append_partial("committed", who="edge")
        before_vector = dict(sync.get_public_status()["vector"])
        original_open = builtins.open

        class TornAppend:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                self.stream.__enter__()
                return self

            def __exit__(self, *args):
                return self.stream.__exit__(*args)

            def write(self, value):
                self.stream.write(value[: len(value) // 2])
                self.stream.flush()
                raise OSError("partial WAL write")

        def torn_open(path, mode="r", *args, **kwargs):
            stream = original_open(path, mode, *args, **kwargs)
            if str(path) == sync.wal_path and mode == "a":
                return TornAppend(stream)
            return stream

        with patch("builtins.open", side_effect=torn_open):
            with self.assertRaises(OSError):
                sync.append_partial("not-committed", who="edge")

        self.assertEqual(sync.replay_partial_log(), "committed")
        self.assertEqual(sync.get_public_status()["vector"], before_vector)
        self.assertIn("outcome uncertain", sync.get_public_status()["wal_replay_error"])
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.replay_partial_log(), "committed")
        self.assertIn("invalid JSON", recovered.get_public_status()["wal_replay_error"])
        with self.assertRaises(RuntimeError):
            recovered.append_partial("blocked", who="edge")

    def test_corrupt_snapshot_blocks_writes_and_preserves_evidence(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("summarize", "health_report", {"target": "local"})
        sync.append_partial("committed", who="edge")
        self.assertTrue(sync.save())
        snapshot = Path(sync.path)
        snapshot.write_text("{torn snapshot", encoding="utf-8")
        before_snapshot = snapshot.read_bytes()
        before_wal = Path(sync.wal_path).read_bytes()

        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertIn("snapshot load failed", recovered.get_public_status()["wal_replay_error"])
        with self.assertRaises(RuntimeError):
            recovered.append_partial("blocked", who="edge")
        self.assertFalse(recovered.save())
        recovered._compact_wal()
        self.assertEqual(snapshot.read_bytes(), before_snapshot)
        self.assertEqual(Path(sync.wal_path).read_bytes(), before_wal)

    def test_partial_replays_after_snapshot_failure(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        task_id = sync.begin_task("请总结", "health_report", {"target": "local"})
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            for _ in range(sync.PARTIAL_FLUSH_EVERY):
                sync.append_partial("一", who="edge")
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.get_public_status()["task_id"], task_id)
        self.assertEqual(recovered.replay_partial_log(), "一" * sync.PARTIAL_FLUSH_EVERY)
        self.assertEqual(recovered._state["lease"], sync._state["lease"])

    def test_lease_release_and_acquire_replay_without_snapshot(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            sync.release_lease("edge")
            self.assertTrue(sync.acquire_lease("cloud"))
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.get_public_status()["lease_holder"], "cloud")
        self.assertFalse(recovered.acquire_lease("edge"))

    def test_lease_wal_failure_keeps_prior_holder(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        before = dict(sync._state["lease"])
        original_open = builtins.open

        def fail_wal(path, mode="r", *args, **kwargs):
            if str(path) == sync.wal_path and mode == "a":
                raise OSError("WAL unavailable")
            return original_open(path, mode, *args, **kwargs)

        with patch("builtins.open", side_effect=fail_wal):
            with self.assertRaises(OSError):
                sync.release_lease("edge")
            with self.assertRaises(OSError):
                sync.renew_lease("edge")
        self.assertEqual(sync._state["lease"], before)

    def test_lease_renewal_replays_after_snapshot_failure(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            self.assertTrue(sync.renew_lease("edge"))
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered._state["lease"], sync._state["lease"])

    def test_failed_snapshot_does_not_compact_wal(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        sync.append_partial("必须保留", who="edge")
        before = Path(sync.wal_path).read_bytes()
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            sync._compact_wal()
        self.assertEqual(Path(sync.wal_path).read_bytes(), before)

    def test_step_detail_replays_without_snapshot(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"}, plan_steps=[{"name": "收集"}])
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            sync.mark_step(0, "done", "已取得记录")
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered._state["active_task"]["step_status"][0]["status"], "done")
        self.assertEqual(recovered._state["active_task"]["step_status"][0]["detail"], "已取得记录")

    def test_complete_replays_answer_after_snapshot_failure(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            sync.complete_task("已完成的回答", "local")
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertIsNone(recovered._state["active_task"])
        self.assertIsNone(recovered._state["lease"])
        self.assertEqual(recovered._state["conversation"][-1]["content"], "已完成的回答")

    def test_fail_replays_error_after_snapshot_failure(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            sync.fail_task("网络中断")
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered._state["active_task"]["status"], "failed")
        self.assertEqual(recovered._state["active_task"]["error"], "网络中断")
        self.assertIsNone(recovered._state["lease"])

    def test_failed_terminal_wal_does_not_publish_completion(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        original_append = sync._append_wal

        def fail_complete(event_type, *args, **kwargs):
            if event_type == "complete":
                raise OSError("WAL unavailable")
            return original_append(event_type, *args, **kwargs)

        with patch.object(sync, "_append_wal", side_effect=fail_complete):
            with self.assertRaises(OSError):
                sync.complete_task("未提交回答", "local")
        self.assertIsNotNone(sync._state["active_task"])
        self.assertEqual(sync._state["conversation"], [])

    def test_handoff_replays_route_and_lease_without_snapshot(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            sync.switch_target("cloud", "本地超时")
        recovered = EdgeCloudStateSync(self.temp.name)
        task = recovered._state["active_task"]
        self.assertEqual(task["execution_target"], "cloud")
        self.assertEqual(task["route"]["handoff_reason"], "本地超时")
        self.assertEqual(task["saga_phase"], "handoff")
        self.assertEqual(recovered._state["lease"]["holder"], "cloud")

    def test_failed_handoff_wal_keeps_route_and_lease(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        original_append = sync._append_wal

        def fail_handoff(event_type, *args, **kwargs):
            if event_type == "handoff":
                raise OSError("WAL unavailable")
            return original_append(event_type, *args, **kwargs)

        with patch.object(sync, "_append_wal", side_effect=fail_handoff):
            with self.assertRaises(OSError):
                sync.switch_target("cloud", "本地超时")
        self.assertEqual(sync._state["active_task"]["execution_target"], "local")
        self.assertEqual(sync._state["active_task"]["route"]["target"], "local")
        self.assertEqual(sync._state["lease"]["holder"], "edge")

    def test_compensation_replays_route_and_lease_without_snapshot(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "cloud"})
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            sync.compensate_handoff("云端超时")
        recovered = EdgeCloudStateSync(self.temp.name)
        task = recovered._state["active_task"]
        self.assertEqual(task["execution_target"], "local")
        self.assertEqual(task["route"]["handoff_reason"], "云端超时")
        self.assertTrue(task["route"]["compensated"])
        self.assertEqual(task["saga_phase"], "compensate")
        self.assertEqual(recovered._state["lease"]["holder"], "edge")

    def test_failed_compensation_wal_keeps_cloud_route_and_lease(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "cloud"})
        original_append = sync._append_wal

        def fail_compensation(event_type, *args, **kwargs):
            if event_type == "compensate":
                raise OSError("WAL unavailable")
            return original_append(event_type, *args, **kwargs)

        with patch.object(sync, "_append_wal", side_effect=fail_compensation):
            with self.assertRaises(OSError):
                sync.compensate_handoff("云端超时")
        self.assertEqual(sync._state["active_task"]["execution_target"], "cloud")
        self.assertEqual(sync._state["active_task"]["route"]["target"], "cloud")
        self.assertEqual(sync._state["lease"]["holder"], "cloud")

    def test_failed_saga_and_checkpoint_wal_do_not_advance_state(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        task = sync._state["active_task"]
        prior_phase = task["saga_phase"]
        prior_log = list(task["saga_log"])
        prior_checkpoint = dict(task["latest_checkpoint"])
        original_append = sync._append_wal

        def fail_events(event_type, *args, **kwargs):
            if event_type in ("saga", "checkpoint"):
                raise OSError("WAL unavailable")
            return original_append(event_type, *args, **kwargs)

        with patch.object(sync, "_append_wal", side_effect=fail_events):
            with self.assertRaises(OSError):
                sync.advance_saga("reasoning", "开始推理")
            with self.assertRaises(OSError):
                sync.write_checkpoint(reason="manual", force=True)
        self.assertEqual(task["saga_phase"], prior_phase)
        self.assertEqual(task["saga_log"], prior_log)
        self.assertEqual(task["latest_checkpoint"], prior_checkpoint)

    def test_projection_replays_after_snapshot_failure(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "cloud"})
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            packet = sync.snapshot_for_cloud("请总结", "背景", lambda text: text)
        recovered = EdgeCloudStateSync(self.temp.name)
        projection = recovered._state["active_task"]["cloud_projection"]
        self.assertEqual(projection["id"], packet["projection_id"])
        self.assertEqual(projection["vector"], packet["vector"])
        self.assertEqual(recovered._state["lease"]["holder"], "cloud")

    def test_failed_projection_wal_does_not_publish_anchor(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "cloud"})
        original_append = sync._append_wal

        def fail_projection(event_type, *args, **kwargs):
            if event_type == "projection":
                raise OSError("WAL unavailable")
            return original_append(event_type, *args, **kwargs)

        with patch.object(sync, "_append_wal", side_effect=fail_projection):
            with self.assertRaises(OSError):
                sync.snapshot_for_cloud("请总结", "背景", lambda text: text)
        self.assertNotIn("cloud_projection", sync._state["active_task"])

    def test_projection_merge_replays_idempotently_without_snapshot(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        task_id = sync.begin_task("请总结", "health_report", {"target": "cloud"})
        sync.append_partial("已有内容", who="cloud")
        packet = sync.snapshot_for_cloud("请总结", "背景", lambda text: text)
        vector = dict(packet["vector"])
        vector["cloud"] += 1
        continuation = "，新内容"
        delta = {
            "task_id": task_id,
            "projection_id": packet["projection_id"],
            "continuation": continuation,
            "continuation_hash": hashlib.sha256(continuation.encode("utf-8")).hexdigest()[:16],
            "vector": vector,
        }
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            self.assertEqual(sync.merge_remote_delta(delta)["reason"], "projection_continuation")
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.replay_partial_log(), "已有内容，新内容")
        self.assertEqual(recovered.merge_remote_delta(delta)["reason"], "already_merged")
        self.assertTrue(recovered.verify_partial_integrity())

    def test_failed_projection_merge_wal_keeps_partial_and_anchor(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        task_id = sync.begin_task("请总结", "health_report", {"target": "cloud"})
        packet = sync.snapshot_for_cloud("请总结", "背景", lambda text: text)
        vector = dict(packet["vector"])
        vector["cloud"] += 1
        continuation = "未提交内容"
        delta = {
            "task_id": task_id,
            "projection_id": packet["projection_id"],
            "continuation": continuation,
            "continuation_hash": hashlib.sha256(continuation.encode("utf-8")).hexdigest()[:16],
            "vector": vector,
        }
        original_append = sync._append_wal

        def fail_partial(event_type, *args, **kwargs):
            if event_type == "partial":
                raise OSError("WAL unavailable")
            return original_append(event_type, *args, **kwargs)

        with patch.object(sync, "_append_wal", side_effect=fail_partial):
            with self.assertRaises(OSError):
                sync.merge_remote_delta(delta)
        self.assertEqual(sync.replay_partial_log(), "")
        self.assertIsNone(sync._state["active_task"]["cloud_projection"]["accepted_hash"])

    def test_legacy_chunk_merge_replays_without_snapshot(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        task_id = sync.begin_task("请总结", "health_report", {"target": "cloud"})
        sync.append_partial("已有内容", who="cloud")
        vector = dict(sync._state["vector"])
        vector["cloud"] += 1
        text = "已有内容续写"
        delta = {
            "task_id": task_id, "vector": vector,
            "partial_chunks": [{"who": "cloud", "seq": vector, "text": "续写"}],
            "partial_hash": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
        }
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            self.assertTrue(sync.merge_remote_delta(delta)["merged"])
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.replay_partial_log(), text)

    def test_failed_legacy_merge_wal_keeps_partial(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        task_id = sync.begin_task("请总结", "health_report", {"target": "cloud"})
        sync.append_partial("已有内容", who="cloud")
        vector = dict(sync._state["vector"])
        vector["cloud"] += 1
        delta = {
            "task_id": task_id, "vector": vector,
            "partial_chunks": [{"who": "cloud", "seq": vector, "text": "续写"}],
            "partial_hash": hashlib.sha256("已有内容续写".encode("utf-8")).hexdigest()[:16],
        }
        original_append = sync._append_wal

        def fail_merge(event_type, *args, **kwargs):
            if event_type == "merge":
                raise OSError("WAL unavailable")
            return original_append(event_type, *args, **kwargs)

        with patch.object(sync, "_append_wal", side_effect=fail_merge):
            with self.assertRaises(OSError):
                sync.merge_remote_delta(delta)
        self.assertEqual(sync.replay_partial_log(), "已有内容")

    def test_legacy_full_text_merge_replays_without_snapshot(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        task_id = sync.begin_task("请总结", "health_report", {"target": "cloud"})
        sync.append_partial("已有内容", who="cloud")
        vector = dict(sync._state["vector"])
        vector["cloud"] += 1
        text = "已有内容续写"
        delta = {
            "task_id": task_id, "vector": vector,
            "partial_response": text, "partial_len": len(text),
            "partial_hash": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
        }
        with patch("utils.edge_cloud_state.os.replace", side_effect=OSError("snapshot unavailable")):
            self.assertEqual(sync.merge_remote_delta(delta)["reason"], "take_remote_partial")
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.replay_partial_log(), text)
        self.assertTrue(recovered.verify_partial_integrity())

    def test_partial_text_survives_bounded_log_and_restart(self) -> None:
        with patch.object(EdgeCloudStateSync, "MAX_PARTIAL_LOG", 4):
            sync = EdgeCloudStateSync(self.temp.name)
            sync.begin_task("请总结", "health_report", {"target": "cloud"})
            for part in "abcdef":
                sync.append_partial(part, who="cloud")
            self.assertEqual(sync.replay_partial_log(), "abcdef")
            self.assertEqual(len(sync._state["active_task"]["partial_log"]), 4)
            recovered = EdgeCloudStateSync(self.temp.name)
            self.assertEqual(recovered.replay_partial_log(), "abcdef")
            self.assertEqual(len(recovered._state["active_task"]["partial_log"]), 4)
            events = [json.loads(line) for line in Path(sync.wal_path).read_text(encoding="utf-8").splitlines()]
            self.assertTrue(all("partial" not in event["payload"]
                                for event in events if event["type"] == "partial"))

    def test_corrupt_wal_stops_replay_and_blocks_new_writes(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("请总结", "health_report", {"target": "local"})
        next_vector = dict(sync._state["vector"])
        next_vector["cloud"] += 1
        later_event = {
            "type": "lease", "seq": next_vector, "who": "cloud", "at": "later",
            "payload": {"lease": {"holder": "cloud", "expires_at": 9999999999}},
        }
        with open(sync.wal_path, "a", encoding="utf-8") as stream:
            stream.write("{invalid JSON\n")
            stream.write(json.dumps(later_event) + "\n")
        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered._state["lease"]["holder"], "edge")
        self.assertIn("invalid JSON", recovered.get_public_status()["wal_replay_error"])
        with self.assertRaises(RuntimeError):
            recovered.release_lease("edge")

    def test_unknown_wal_event_stops_before_later_valid_event(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        sync.begin_task("summarize", "health_report", {"target": "local"})
        before_vector = dict(sync.get_public_status()["vector"])
        next_vector = dict(before_vector)
        next_vector["cloud"] += 1
        events = [
            {"type": "unknown", "seq": next_vector, "who": "cloud", "at": "later", "payload": {}},
            {"type": "lease", "seq": next_vector, "who": "cloud", "at": "later",
             "payload": {"lease": {"holder": "cloud", "expires_at": 9999999999}}},
        ]
        with open(sync.wal_path, "a", encoding="utf-8") as stream:
            for event in events:
                stream.write(json.dumps(event) + "\n")

        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.get_public_status()["vector"], before_vector)
        self.assertEqual(recovered._state["lease"]["holder"], "edge")
        self.assertIn("invalid event structure", recovered.get_public_status()["wal_replay_error"])
        with self.assertRaises(RuntimeError):
            recovered.release_lease("edge")

    def test_partial_event_without_text_stops_replay(self) -> None:
        sync = EdgeCloudStateSync(self.temp.name)
        task_id = sync.begin_task("summarize", "health_report", {"target": "local"})
        sync.append_partial("committed", who="edge")
        before_vector = dict(sync.get_public_status()["vector"])
        next_vector = dict(before_vector)
        next_vector["edge"] += 1
        malformed = {
            "type": "partial", "seq": next_vector, "who": "edge", "at": "later",
            "payload": {"task_id": task_id, "log_entry": {"id": "empty"}},
        }
        with open(sync.wal_path, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(malformed) + "\n")

        recovered = EdgeCloudStateSync(self.temp.name)
        self.assertEqual(recovered.replay_partial_log(), "committed")
        self.assertEqual(recovered.get_public_status()["vector"], before_vector)
        self.assertIn("invalid event structure", recovered.get_public_status()["wal_replay_error"])


if __name__ == "__main__":
    unittest.main()
