"""WAL replay refreshes checkpoints and rejects altered fragment content."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "med_agent"))

from utils.edge_cloud_state import EdgeCloudStateSync


class WalPartialHashReplayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.sync = EdgeCloudStateSync(self.temp.name)
        self.sync.begin_task("summarize", "health_report", {"target": "local"})
        self.sync.append_partial("seed", who="edge")
        self.sync.write_checkpoint(reason="barrier", backend="local", force=True)
        self.barrier_vector = self.sync.get_public_status()["vector"]
        self.sync.append_partial("tail", who="edge")

    def _edit_tail_event(self, edit):
        path = Path(self.sync.wal_path)
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        tail = next(event for event in reversed(events) if event["type"] == "partial")
        edit(tail["payload"])
        path.write_text("\n".join(json.dumps(event, ensure_ascii=False) for event in events) + "\n",
                        encoding="utf-8")

    def test_replay_matches_latest_fragment_hash(self):
        recovered = EdgeCloudStateSync(self.temp.name)
        status = recovered.get_public_status()
        self.assertEqual(recovered.replay_partial_log(), "seedtail")
        self.assertTrue(status["partial_integrity_ok"])
        self.assertIsNone(status["wal_replay_error"])

    def test_altered_fragment_fails_before_vector_advances(self):
        self._edit_tail_event(lambda payload: payload["log_entry"].update(text="evil"))
        recovered = EdgeCloudStateSync(self.temp.name)
        status = recovered.get_public_status()
        self.assertIn("unapplied event", status["wal_replay_error"])
        self.assertEqual(status["vector"], self.barrier_vector)
        self.assertEqual(recovered.replay_partial_log(), "seed")

    def test_legacy_fragment_without_hash_refreshes_checkpoint(self):
        self._edit_tail_event(lambda payload: payload.pop("partial_hash"))
        recovered = EdgeCloudStateSync(self.temp.name)
        status = recovered.get_public_status()
        self.assertEqual(recovered.replay_partial_log(), "seedtail")
        self.assertTrue(status["partial_integrity_ok"])
        self.assertIsNone(status["wal_replay_error"])


if __name__ == "__main__":
    unittest.main()
