"""多模态健康事件时间线（Health Event Timeline）。

非侵入式时间对齐与聚合：对来自语音、体征、图像等不同设备/模态的观测，先依据设备
时钟偏移做统一时间校正，再以滑动时间窗口做单链聚类，把时间相近的多模态观测聚合为
“一次健康事件”，并生成可注入小脑数据包（context packet）的结构化结果。

零训练 / 无模型依赖：纯时间窗规则，可独立运行。提供对齐误差与成对事件关联准确率
的量化接口。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Dict, List, Optional, Sequence

# 默认聚合窗口（毫秒）：相邻观测间隔不超过该值即视为同一健康事件
DEFAULT_WINDOW_MS = 300_000.0


@dataclass
class ModalityEvent:
    """单个多模态观测；校正后的时间统一为 Unix/相对毫秒。"""

    modality: str  # voice / vital / image
    local_ts: float
    device_id: str
    payload: Dict[str, Any] = field(default_factory=dict)
    clock_offset_ms: float = 0.0  # 设备相对统一基准的时钟偏移
    event_id: str = ""
    timestamp_unit: str = "auto"  # s | ms；auto 兼容 Unix 秒、Unix 毫秒及相对毫秒

    @property
    def corrected_ts(self) -> float:
        if not math.isfinite(self.local_ts) or not math.isfinite(self.clock_offset_ms):
            raise ValueError("timestamps and clock offsets must be finite")
        if self.timestamp_unit not in ("auto", "s", "ms"):
            raise ValueError("timestamp_unit must be s, ms or auto")
        seconds = self.timestamp_unit == "s" or (
            self.timestamp_unit == "auto" and 1e8 <= abs(self.local_ts) < 1e11
        )
        return self.local_ts * (1000.0 if seconds else 1.0) - self.clock_offset_ms


@dataclass
class HealthEvent:
    """聚合后的一次健康事件。"""

    event_id: str
    members: List[ModalityEvent]
    anchor_ts: float
    start_ts: float
    end_ts: float

    @property
    def modalities(self) -> List[str]:
        return sorted({m.modality for m in self.members})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "anchor_ts": self.anchor_ts,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "modalities": self.modalities,
            "members": [
                {
                    "event_id": m.event_id,
                    "modality": m.modality,
                    "device_id": m.device_id,
                    "corrected_ts": m.corrected_ts,
                    "payload": m.payload,
                }
                for m in self.members
            ],
        }


class HealthEventTimeline:
    """时间校正 + 滑动窗口聚合 + 小脑数据包生成。"""

    def __init__(self, window_gap_ms: float = DEFAULT_WINDOW_MS) -> None:
        self.window_gap_ms = window_gap_ms

    def aggregate(self, events: Sequence[ModalityEvent]) -> List[HealthEvent]:
        """按校正时间排序后做单链时间聚类。"""
        ordered = sorted(events, key=lambda e: e.corrected_ts)
        groups: List[List[ModalityEvent]] = []
        current: List[ModalityEvent] = []
        prev_ts: Optional[float] = None
        for ev in ordered:
            ts = ev.corrected_ts
            gap = None if prev_ts is None else ts - prev_ts
            if prev_ts is None or gap <= self.window_gap_ms:
                current.append(ev)
            else:
                groups.append(current)
                current = [ev]
            prev_ts = ts
        if current:
            groups.append(current)

        result: List[HealthEvent] = []
        for i, group in enumerate(groups):
            corrected = [m.corrected_ts for m in group]
            anchor = min(corrected)
            result.append(
                HealthEvent(
                    event_id=f"HE-{i + 1:03d}",
                    members=group,
                    anchor_ts=anchor,
                    start_ts=min(corrected),
                    end_ts=max(corrected),
                )
            )
        return result

    # ------------------------------------------------------------------
    def build_context_packet(self, health_event: HealthEvent, max_members: int = 12) -> Dict[str, Any]:
        """生成可注入小脑数据包的结构化对象。"""
        by_modality: Dict[str, List[Dict[str, Any]]] = {}
        selected = sorted(health_event.members, key=lambda m: m.corrected_ts)[-max_members:]
        for m in selected:
            by_modality.setdefault(m.modality, []).append(m.payload)
        return {
            "event_id": health_event.event_id,
            "anchor_ts": health_event.anchor_ts,
            "window": [health_event.start_ts, health_event.end_ts],
            "modalities": health_event.modalities,
            "member_count": len(health_event.members),
            "included_count": len(selected),
            "data": by_modality,
        }

    # ------------------------------------------------------------------
    @staticmethod
    def alignment_error(health_event: HealthEvent, use_corrected: bool = True) -> Dict[str, float]:
        """事件内各观测相对锚点的对齐误差（ms）。"""
        if use_corrected:
            ts = [m.corrected_ts for m in health_event.members]
            anchor = health_event.anchor_ts
        else:
            ts = [m.corrected_ts + m.clock_offset_ms for m in health_event.members]
            anchor = min(ts) if ts else 0.0
        if not ts:
            return {"mean_ms": 0.0, "max_ms": 0.0}
        deviations = [abs(t - anchor) for t in ts]
        return {
            "mean_ms": round(sum(deviations) / len(deviations), 3),
            "max_ms": round(max(deviations), 3),
        }

    @staticmethod
    def clock_sync_residual(
        events: Sequence[ModalityEvent], use_corrected: bool = True
    ) -> Dict[str, float]:
        """同一物理时刻、不同时钟设备观测的同步残差（ms）。

        用于体现时钟偏移校正的收益：校正前残差由设备偏移决定，校正后应趋近 0。
        """
        ts = [e.corrected_ts if use_corrected else e.corrected_ts + e.clock_offset_ms for e in events]
        if not ts:
            return {"range_ms": 0.0, "rmse_ms": 0.0}
        mean = sum(ts) / len(ts)
        rmse = (sum((t - mean) ** 2 for t in ts) / len(ts)) ** 0.5
        return {
            "range_ms": round(max(ts) - min(ts), 3),
            "rmse_ms": round(rmse, 3),
        }

    @staticmethod
    def pairwise_association_accuracy(
        events: Sequence[ModalityEvent],
        predicted: Sequence[HealthEvent],
        truth_groups: Sequence[Sequence[str]],
    ) -> Dict[str, float]:
        """成对事件关联的 precision / recall / F1。

        truth_groups: 以 event_id 表示的真值会话分组；predicted: 聚合结果。
        """
        truth_map: Dict[str, int] = {}
        for gi, group in enumerate(truth_groups):
            for eid in group:
                truth_map[eid] = gi
        pred_map: Dict[str, int] = {}
        for hi, he in enumerate(predicted):
            for m in he.members:
                pred_map[m.event_id] = hi

        ids = [e.event_id for e in events]
        tp = fp = fn = 0
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = ids[i], ids[j]
                same_truth = a in truth_map and b in truth_map and truth_map[a] == truth_map[b]
                same_pred = a in pred_map and b in pred_map and pred_map[a] == pred_map[b]
                if same_truth and same_pred:
                    tp += 1
                elif not same_truth and same_pred:
                    fp += 1
                elif same_truth and not same_pred:
                    fn += 1
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        return {
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "tp": tp,
            "fp": fp,
            "fn": fn,
        }
