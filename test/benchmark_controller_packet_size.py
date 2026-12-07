"""Measure synthetic cloud packet size as conversation history grows."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src" / "med_agent"))
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.privacy_barrier import PrivacyBarrier


def encoded_size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def run() -> dict:
    rows = []
    for count in (0, 6, 20, 100):
        with tempfile.TemporaryDirectory(prefix="medagent_packet_size_") as temp:
            sync = EdgeCloudStateSync(temp)
            sync.begin_task("总结近期记录", "health_report", {"target": "cloud"})
            conversation = [
                {"id": f"turn-{index:04d}", "role": "user", "content": "请总结这周的血压和饮食记录。"}
                for index in range(count)
            ]
            sync._state["conversation"] = conversation
            barrier = PrivacyBarrier()
            packet = sync.snapshot_for_cloud(
                sanitized_user="总结近期记录",
                sanitized_context="健康记录摘要",
                sanitize_text=lambda text: barrier.sanitize(text).text,
            )
            rows.append({
                "conversation_turns": count,
                "full_conversation_bytes": encoded_size(conversation),
                "cloud_packet_bytes": encoded_size(packet),
                "included_recent_turns": len(packet["recent_conversation"]),
            })
    source = ROOT.parent / "src" / "med_agent" / "utils" / "edge_cloud_state.py"
    return {
        "evaluation_type": "synthetic_packet_size_scaling",
        "controller_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "serialization": "UTF-8 compact JSON, ensure_ascii=False",
        "conversation_text": "fixed repeated synthetic sentence, fixed-width turn IDs",
        "rows": rows,
        "limitations": [
            "Directly injects synthetic conversation into state; no actual network transport.",
            "Full-conversation bytes are a serialization baseline, not an implemented competitor.",
            "Does not measure handoff success, latency, or recovery under packet loss.",
        ],
    }


if __name__ == "__main__":
    result = run()
    output = ROOT / "controller_packet_size_result.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["rows"], ensure_ascii=False))
