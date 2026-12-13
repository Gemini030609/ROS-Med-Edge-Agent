#!/usr/bin/env python3
"""Run the patent specification's local paths on this machine.

This uses the cerebellum, privacy barrier, medication shield and continuity
controller that the specification describes. It does not call a brain for the
reminder embodiment, and it keeps runtime files in a temporary directory.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "med_agent"))

from utils.agent_core import AgentCore
from utils.cerebellum import Cerebellum
from utils.dynamic_router import DynamicRouter
from utils.edge_cloud_state import EdgeCloudStateSync
from utils.human_approval import HumanApprovalGate
from utils.medication_safety_guard import MedicationSafetyGuard
from utils.privacy_barrier import PrivacyBarrier
from utils.reminder_store import ReminderStore


class Brain:
    def __init__(self):
        self.calls = []

    def reason(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        raise AssertionError("fast-loop embodiment called a brain")


def main() -> int:
    evidence = {}
    with tempfile.TemporaryDirectory(prefix="patent-spec-") as temp:
        runtime = Path(temp)
        privacy = PrivacyBarrier()
        router = DynamicRouter(privacy)
        sync = EdgeCloudStateSync(str(runtime))
        guard = MedicationSafetyGuard(
            audit_log_path=str(runtime / "medication_safety_audit.jsonl"))
        agent = AgentCore(
            medication_guard=guard,
            reminder_store=ReminderStore(str(runtime)),
            approval_gate=HumanApprovalGate(str(runtime / "approval.jsonl")),
        )
        brain = Brain()
        cerebellum = Cerebellum(
            agent_core=agent,
            cerebrum=brain,
            router=router,
            privacy=privacy,
            state_sync=sync,
            edge_controller=object(),
            enable_cloud_routing=True,
            stream_enabled=False,
        )

        utterance = "提醒我晚上八点吃降压药"
        fast = cerebellum.fast_loop(utterance)
        wal = (runtime / "edge_cloud_wal.jsonl").read_text(encoding="utf-8")
        recovered = EdgeCloudStateSync(str(runtime)).get_public_status()
        evidence["embodiment_1_reminder"] = {
            "utterance": utterance,
            "handled": fast.handled,
            "intent": fast.intent,
            "speech": fast.tts_text,
            "brain_calls": len(brain.calls),
            "approval": bool(fast.agent_result.get("approval_request")),
            "wal_has_begin": '"type": "begin"' in wal or '"event": "begin"' in wal or "begin" in wal,
            "wal_has_complete": "complete" in wal,
            "recovered_active_task": recovered.get("has_active_task"),
            "execution_target": "local",
        }

        raw = "患者张三，电话13800138000，血压180/100，图片 /tmp/skin.jpg"
        cleaned = privacy.sanitize(raw).text
        media_route = router.route(raw, intent="skin_check", has_media=True, network_quality="excellent")
        weak_route = router.route("请比较近三个月的血压变化并给出分步建议", network_quality="weak")
        evidence["privacy_and_route"] = {
            "sanitized": cleaned,
            "phone_left_device": "13800138000" not in cleaned,
            "path_left_device": "/tmp/skin.jpg" not in cleaned,
            "blood_pressure_interval": "区间" in cleaned,
            "media_forces_local": media_route.target == "local" and media_route.privacy_level == "critical",
            "weak_network_forces_local": weak_route.target == "local" and weak_route.force_local,
        }

        decision = guard.review({
            "drug": "布洛芬",
            "dose_mg": 600,
            "frequency_per_day": 3,
            "patient": {"current_medications": ["阿司匹林"], "conditions": ["胃溃疡"]},
        })
        evidence["embodiment_4_shield"] = {
            "allowed": decision.allowed,
            "audited": decision.audited,
            "audit_id": decision.audit_id,
            "rules": [item.rule for item in decision.violations],
            "advice": decision.fallback_advice,
        }

        handoff = EdgeCloudStateSync(str(runtime / "handoff"))
        task_id = handoff.begin_task("请分步比较两种降压方案", "health_report", {"target": "cloud"})
        handoff.append_partial("已有内容", who="cloud")
        packet = handoff.snapshot_for_cloud(
            sanitized_user="请分步比较", sanitized_context="背景",
            sanitize_text=lambda text: privacy.sanitize(text).text,
        )
        handoff.compensate_handoff("network_failed")
        late = dict(packet["vector"])
        late["cloud"] = late.get("cloud", 0) + 1
        rejected = handoff.merge_remote_delta({
            "task_id": task_id,
            "projection_id": packet["projection_id"],
            "continuation": "迟到的云端段落",
            "continuation_hash": "0123456789abcdef",
            "vector": late,
        })
        evidence["embodiment_2_handoff"] = {
            "task_id": task_id,
            "compensation": handoff.get_public_status().get("lease"),
            "late_packet": rejected.get("reason"),
            "kept_text": handoff.replay_partial_log(),
        }

    required = [
        evidence["embodiment_1_reminder"]["handled"] is True,
        evidence["embodiment_1_reminder"]["intent"] == "reminder_set",
        evidence["embodiment_1_reminder"]["brain_calls"] == 0,
        "20:00" in evidence["embodiment_1_reminder"]["speech"],
        evidence["embodiment_1_reminder"]["approval"] is True,
        evidence["embodiment_1_reminder"]["wal_has_begin"] is True,
        evidence["embodiment_1_reminder"]["wal_has_complete"] is True,
        evidence["embodiment_1_reminder"]["recovered_active_task"] is False,
        evidence["privacy_and_route"]["phone_left_device"] is True,
        evidence["privacy_and_route"]["path_left_device"] is True,
        evidence["privacy_and_route"]["blood_pressure_interval"] is True,
        evidence["privacy_and_route"]["media_forces_local"] is True,
        evidence["privacy_and_route"]["weak_network_forces_local"] is True,
        evidence["embodiment_4_shield"]["allowed"] is False,
        evidence["embodiment_4_shield"]["audited"] is True,
        {"dose_single_over_limit", "dose_daily_over_limit", "drug_interaction", "contraindication"}
        <= set(evidence["embodiment_4_shield"]["rules"]),
        evidence["embodiment_2_handoff"]["late_packet"] == "cloud_lease_released",
        evidence["embodiment_2_handoff"]["kept_text"] == "已有内容",
    ]
    evidence["passed"] = all(required)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
