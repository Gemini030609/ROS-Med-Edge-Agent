"""主动预测式健康干预（Proactive Health Monitor）。

非侵入式旁路监测：对体征时间序列施加统计过程控制（SPC）规则与医学绝对阈值，在
病情真正越过危急阈值之前，依据连续超限、单调趋势、均值偏移等先兆提前预警，并按
预警级别驱动分级升级链（本地语音 → 多设备/家属推送 → 紧急联系人），逐级记录延迟。

零训练 / 无模型依赖：基线均值与标准差由历史样本滚动统计，阈值默认与
config/health_rules.yaml 对齐，可独立运行。内置报警状态机，同一恶化周期内同级
信号不重复报警，仅在级别升高时产生升级事件。
"""

from __future__ import annotations

import statistics
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# 与 health_rules.yaml 对齐的默认医学阈值（收缩压 mmHg / 血糖 mmol/L 等）
DEFAULT_THRESHOLDS: Dict[str, Dict[str, float]] = {
    "sbp": {"normal": 120, "stage1": 140, "stage2": 160, "crisis": 180},
    "dbp": {"normal": 80, "stage1": 90, "stage2": 100, "crisis": 120},
    "glucose_fasting": {"normal": 6.1, "stage1": 7.0, "stage2": 11.1, "crisis": 16.7},
    "glucose_postprandial": {"normal": 7.8, "stage1": 11.1, "stage2": 16.7, "crisis": 22.0},
}

_LEVEL_RANK = {"watch": 1, "warning": 2, "critical": 3}


@dataclass
class VitalSample:
    """单个体征测量点。"""

    ts: float
    value: float


@dataclass
class EscalationStep:
    channel: str
    status: str
    latency_ms: float
    ts: float


@dataclass
class AlertEvent:
    """预警事件。"""

    level: str  # watch / warning / critical
    rule: str
    message: str
    sample_index: int
    detected_ts: float
    value: float
    escalation_steps: List[EscalationStep] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# 升级链定义：级别越高，触达通道越广
ESCALATION_CHAIN: Dict[str, List[str]] = {
    "watch": ["local_voice"],
    "warning": ["local_voice", "family_push"],
    "critical": ["local_voice", "family_push", "emergency_contact"],
}


class ProactiveHealthMonitor:
    """流式 SPC 健康监测与分级升级。"""

    def __init__(
        self,
        metric: str = "sbp",
        thresholds: Optional[Dict[str, float]] = None,
        baseline_window: int = 24,
        min_std: Optional[float] = None,
        channel_handlers: Optional[Dict[str, Callable[[AlertEvent], Optional[str]]]] = None,
        channel_latency_ms: Optional[Dict[str, float]] = None,
    ) -> None:
        self.metric = metric
        self.thresholds = thresholds or DEFAULT_THRESHOLDS.get(metric, {})
        self.baseline_window = baseline_window
        self.min_std = min_std
        self.samples: List[VitalSample] = []
        self.channel_handlers = channel_handlers or {}
        self.channel_latency_ms = channel_latency_ms or {}
        # 报警状态机：当前活跃级别，回落正常后复位
        self._active_level: Optional[str] = None

    # ------------------------------------------------------------------
    def feed(self, ts: float, value: float) -> Optional[AlertEvent]:
        """追加一个测量点并即时评估，命中规则返回预警事件。"""
        idx = len(self.samples)
        self.samples.append(VitalSample(ts, float(value)))
        return self._evaluate(idx)

    def analyze_series(self, series: Sequence[VitalSample]) -> List[AlertEvent]:
        """批量分析整段序列，返回所有预警事件。"""
        self.samples = []
        self._active_level = None
        events: List[AlertEvent] = []
        for i, s in enumerate(series):
            self.samples.append(s)
            event = self._evaluate(i)
            if event:
                events.append(event)
        return events

    # ------------------------------------------------------------------
    def _baseline(self) -> Optional[Tuple[float, float]]:
        window = self.samples[: self.baseline_window]
        if len(window) < 6:
            return None
        vals = [s.value for s in window]
        mean = statistics.mean(vals)
        # 无偏样本标准差（n-1），缓解小样本对总体离散度的系统性低估
        std = statistics.stdev(vals) if len(vals) >= 2 else 1e-6
        if self.min_std is not None and std < self.min_std:
            std = self.min_std  # 控制限不窄于已知测量噪声
        return mean, std

    def _medical_level(self, value: float) -> Optional[str]:
        t = self.thresholds
        if t.get("crisis") is not None and value >= t["crisis"]:
            return "critical"
        if t.get("stage2") is not None and value >= t["stage2"]:
            return "warning"
        if t.get("stage1") is not None and value >= t["stage1"]:
            return "watch"
        return None

    def _spc_signal(self, values: List[float], mean: Optional[float], std: Optional[float]):
        """返回 (规则名, 统计级别)，无信号返回 None。"""
        if mean is None:
            return None
        # 单点超均值 +3σ
        if values[-1] >= mean + 3 * std:
            return ("three_sigma", "warning")
        # 最近 3 点中 2 点 ≥ 均值 +2σ
        if len(values) >= 3 and sum(1 for v in values[-3:] if v >= mean + 2 * std) >= 2:
            return ("two_of_three_2sigma", "warning")
        # 连续 6 点单调非递减且净增达到 1 个基线标准差（趋势，幅度门槛抑制噪声）
        if len(values) >= 6:
            r = values[-6:]
            if all(r[i] <= r[i + 1] for i in range(5)) and (r[-1] - r[0]) >= std:
                return ("six_point_trend", "warning")
        # 连续 8 点位于均值同侧且偏移幅度达到 1 个基线标准差
        if len(values) >= 8:
            r = values[-8:]
            if all(v > mean for v in r) and (statistics.mean(r) - mean) >= std:
                return ("eight_point_shift", "watch")
        return None

    # ------------------------------------------------------------------
    def _evaluate(self, idx: int) -> Optional[AlertEvent]:
        current = self.samples[idx]
        values = [s.value for s in self.samples]
        base = self._baseline()
        mean, std = base if base else (None, None)

        med = self._medical_level(current.value)
        spc = self._spc_signal(values, mean, std)

        chosen: Optional[Tuple[str, str, str]] = None
        if med == "critical":
            chosen = ("critical", "absolute_crisis",
                      f"{self.metric}={current.value:g} 已达危急阈值 {self.thresholds['crisis']:g}")
        elif spc is not None and med is not None:
            # 统计信号（灵敏度）与医学绝对阈值（防误报确认）同时成立才干预
            sname, slevel = spc
            level = slevel if _LEVEL_RANK[slevel] >= _LEVEL_RANK[med] else med
            chosen = (level, sname, f"统计规则{sname}提前预警，当前{self.metric}={current.value:g}")
        elif med is not None:
            chosen = (med, "medical_threshold",
                      f"{self.metric}={current.value:g} 越过医学阈值（{med}）")

        if chosen is None:
            self._active_level = None  # 回落正常，状态复位
            return None

        level, rule, message = chosen
        # 报警抑制：同一恶化周期内，同级或更低信号不重复，仅升级时再发
        if self._active_level is not None and _LEVEL_RANK[level] <= _LEVEL_RANK[self._active_level]:
            return None
        self._active_level = level

        event = AlertEvent(
            level=level,
            rule=rule,
            message=message,
            sample_index=idx,
            detected_ts=current.ts,
            value=current.value,
        )
        event.escalation_steps = self._run_escalation(event)
        return event

    # ------------------------------------------------------------------
    def _run_escalation(self, event: AlertEvent) -> List[EscalationStep]:
        steps: List[EscalationStep] = []
        for channel in ESCALATION_CHAIN[event.level]:
            t0 = time.perf_counter()
            simulated = self.channel_latency_ms.get(channel, 0.0)
            if simulated:
                time.sleep(simulated / 1000.0)
            try:
                handler = self.channel_handlers.get(channel)
                if handler:
                    status = handler(event) or "delivered"
                else:
                    status = "unconfigured"
            except Exception as exc:  # 通道失败不阻断后续升级
                status = f"failed:{type(exc).__name__}"
            latency_ms = (time.perf_counter() - t0) * 1000.0
            steps.append(
                EscalationStep(channel=channel, status=status, latency_ms=round(latency_ms, 3), ts=time.time())
            )
        return steps

    # ------------------------------------------------------------------
    @staticmethod
    def threshold_only_index(series: Sequence[VitalSample], crisis: float) -> Optional[int]:
        """基线对照：简单阈值法，仅单点越 crisis 才报警。"""
        for i, s in enumerate(series):
            if s.value >= crisis:
                return i
        return None
