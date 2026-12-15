from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import floor


class GatePressure(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True, slots=True)
class GateConfig:
    gate_min: int = 1
    gate_max: int = 8
    useful_concurrency: int = 2
    additive_step: int = 2
    decrease_factor: float = 0.75
    increase_cooldown_seconds: float = 45.0
    decrease_holdoff_seconds: float = 30.0
    db_high_persistence: int = 2
    queue_persistence: int = 2
    admission_wait_up_ms: float = 20.0
    slo_ms: float = 400.0
    query_p95_high_ratio: float = 2.0
    query_p95_low_ratio: float = 1.25
    session_high_ratio: float = 0.85
    session_low_ratio: float = 0.65
    db_wait_high_fraction: float = 0.25
    db_wait_low_fraction: float = 0.05

    def __post_init__(self) -> None:
        if self.gate_min < 1 or self.gate_max < self.gate_min:
            raise ValueError("invalid gate bounds")
        if self.useful_concurrency < 1:
            raise ValueError("useful_concurrency must be positive")
        if self.additive_step < 1:
            raise ValueError("additive_step must be positive")
        if not 0.0 < self.decrease_factor < 1.0:
            raise ValueError("decrease_factor must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class GateObservation:
    active_concurrency: int
    session_ratio: float
    query_p95_ratio: float
    admission_wait_p95_ms: float
    operation_p99_ms: float
    db_wait_fraction: float = 0.0
    errors: int = 0
    admission_rejections: int = 0


@dataclass(frozen=True, slots=True)
class GateState:
    gate_limit: int
    high_streak: int = 0
    low_streak: int = 0
    wants_more_streak: int = 0
    last_change_at: float | None = None
    last_decrease_at: float | None = None


@dataclass(frozen=True, slots=True)
class GateDecision:
    gate_limit: int
    pressure: GatePressure
    wants_more: bool
    reason: str
    state: GateState


def step_gate(state: GateState, obs: GateObservation, cfg: GateConfig, *, now: float) -> GateDecision:
    high_count = sum((
        obs.query_p95_ratio >= cfg.query_p95_high_ratio,
        obs.session_ratio >= cfg.session_high_ratio,
        obs.db_wait_fraction >= cfg.db_wait_high_fraction,
    ))
    all_low = (
        obs.query_p95_ratio < cfg.query_p95_low_ratio
        and obs.session_ratio < cfg.session_low_ratio
        and obs.db_wait_fraction <= cfg.db_wait_low_fraction
    )
    high_streak = state.high_streak + 1 if high_count >= 2 else 0
    low_streak = state.low_streak + 1 if all_low else 0
    if obs.errors > 0 or high_streak >= cfg.db_high_persistence:
        pressure = GatePressure.HIGH
    elif low_streak >= cfg.db_high_persistence:
        pressure = GatePressure.LOW
    else:
        pressure = GatePressure.MEDIUM

    slo_bad = obs.operation_p99_ms > cfg.slo_ms or obs.admission_rejections > 0
    raw_wants_more = obs.admission_wait_p95_ms >= cfg.admission_wait_up_ms and slo_bad
    wants_more_streak = state.wants_more_streak + 1 if raw_wants_more else 0
    wants_more = wants_more_streak >= cfg.queue_persistence

    candidate = state.gate_limit
    reason = "hold"
    decrease_holdoff = state.last_decrease_at is not None and now - state.last_decrease_at < cfg.decrease_holdoff_seconds
    increase_cooldown = state.last_change_at is not None and now - state.last_change_at < cfg.increase_cooldown_seconds
    if pressure is GatePressure.HIGH:
        if decrease_holdoff:
            reason = "database pressure high; decrease hold-off active"
        else:
            candidate = floor(cfg.decrease_factor * state.gate_limit)
            reason = "database pressure high"
    elif wants_more:
        if increase_cooldown:
            reason = "admission pressure present; increase cooldown active"
        else:
            step = cfg.additive_step if pressure is GatePressure.LOW else max(1, floor(cfg.additive_step / 2))
            candidate = state.gate_limit + step
            reason = "admission pressure with database low" if pressure is GatePressure.LOW else "admission pressure with database medium"

    gate_limit = max(cfg.gate_min, min(cfg.gate_max, candidate))
    changed = gate_limit != state.gate_limit
    decreased = gate_limit < state.gate_limit
    next_state = GateState(
        gate_limit=gate_limit,
        high_streak=0 if changed else high_streak,
        low_streak=0 if changed else low_streak,
        wants_more_streak=0 if changed else wants_more_streak,
        last_change_at=now if changed else state.last_change_at,
        last_decrease_at=now if decreased else state.last_decrease_at,
    )
    return GateDecision(gate_limit=gate_limit, pressure=pressure, wants_more=wants_more, reason=reason, state=next_state)
