from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import floor


class DBPressure(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True, slots=True)
class ControllerConfig:
    """Pilot controller parameters. Freeze these values before the official matrix."""

    budget_cap: int
    min_pool_size: int = 1
    additive_step: int = 4
    decrease_factor: float = 0.80
    increase_cooldown_seconds: float = 45.0
    decrease_holdoff_seconds: float = 30.0
    slo_ms: float = 400.0
    db_high_persistence: int = 2
    queue_persistence: int = 2
    admission_wait_up_ms: float = 20.0
    admission_503_share_threshold: float = 0.005
    db_cpu_high: float = 0.80
    db_cpu_low: float = 0.65
    session_high: float = 0.85
    session_low: float = 0.65
    query_p95_high_ratio: float = 2.0
    query_p95_low_ratio: float = 1.25
    db_wait_high_ratio: float = 2.0
    db_wait_low_ratio: float = 1.25

    def __post_init__(self) -> None:
        if self.budget_cap < 1:
            raise ValueError("budget_cap must be positive")
        if self.min_pool_size < 1:
            raise ValueError("min_pool_size must be positive")
        if self.additive_step < 1:
            raise ValueError("additive_step must be positive")
        if not 0.0 < self.decrease_factor < 1.0:
            raise ValueError("decrease_factor must be between 0 and 1")
        if self.increase_cooldown_seconds < 0 or self.decrease_holdoff_seconds < 0:
            raise ValueError("controller timing values cannot be negative")
        if self.db_high_persistence < 1 or self.queue_persistence < 1:
            raise ValueError("persistence counts must be positive")
        if self.admission_wait_up_ms < 0:
            raise ValueError("admission_wait_up_ms cannot be negative")
        if not 0.0 <= self.admission_503_share_threshold <= 1.0:
            raise ValueError("admission_503_share_threshold must be in [0, 1]")


@dataclass(frozen=True, slots=True)
class Observation:
    replicas: int
    db_cpu_fraction: float
    session_ratio: float
    query_p95_ratio: float
    db_wait_ratio: float
    admission_wait_p95_ms: float
    successful_p99_ms: float
    admission_503_share: float = 0.0
    timeouts: int = 0
    connection_errors: int = 0


@dataclass(frozen=True, slots=True)
class DecisionState:
    budget: int
    db_high_streak: int = 0
    db_low_streak: int = 0
    wants_more_streak: int = 0
    last_budget_change_at: float | None = None
    last_decrease_at: float | None = None


@dataclass(frozen=True, slots=True)
class BudgetDecision:
    budget: int
    pressure: DBPressure
    wants_more: bool
    state: DecisionState
    reason: str
    floor_driven: bool = False


def _raw_db_signals(obs: Observation, cfg: ControllerConfig) -> tuple[int, bool, bool]:
    high_count = sum(
        (
            obs.db_cpu_fraction >= cfg.db_cpu_high,
            obs.session_ratio >= cfg.session_high,
            obs.query_p95_ratio >= cfg.query_p95_high_ratio,
            obs.db_wait_ratio >= cfg.db_wait_high_ratio,
        )
    )
    all_low = (
        obs.db_cpu_fraction < cfg.db_cpu_low
        and obs.session_ratio < cfg.session_low
        and obs.query_p95_ratio < cfg.query_p95_low_ratio
        and obs.db_wait_ratio < cfg.db_wait_low_ratio
    )
    emergency_high = obs.connection_errors > 0 or obs.session_ratio >= 0.95
    return high_count, all_low, emergency_high


def step_budget(
    state: DecisionState,
    obs: Observation,
    cfg: ControllerConfig,
    *,
    now: float,
) -> BudgetDecision:
    """Run one pure decision step; pool transitions and acknowledgements happen elsewhere."""

    if obs.replicas < 1:
        raise ValueError("replicas must be at least 1")

    budget_floor = obs.replicas * cfg.min_pool_size
    if budget_floor > cfg.budget_cap:
        raise ValueError("replica count makes the minimum per-pod budget infeasible")

    high_count, all_low, emergency_high = _raw_db_signals(obs, cfg)
    raw_high = high_count >= 2
    high_streak = state.db_high_streak + 1 if raw_high else 0
    low_streak = state.db_low_streak + 1 if all_low else 0

    if emergency_high or high_streak >= cfg.db_high_persistence:
        pressure = DBPressure.HIGH
    elif low_streak >= cfg.db_high_persistence:
        pressure = DBPressure.LOW
    else:
        pressure = DBPressure.MEDIUM

    slo_bad = (
        obs.successful_p99_ms > cfg.slo_ms
        or obs.admission_503_share > cfg.admission_503_share_threshold
        or obs.timeouts > 0
    )
    raw_wants_more = obs.admission_wait_p95_ms >= cfg.admission_wait_up_ms and slo_bad
    wants_more_streak = state.wants_more_streak + 1 if raw_wants_more else 0
    wants_more = wants_more_streak >= cfg.queue_persistence

    candidate = state.budget
    reason = "hold"

    decrease_holdoff_active = (
        state.last_decrease_at is not None
        and now - state.last_decrease_at < cfg.decrease_holdoff_seconds
    )
    increase_cooldown_active = (
        state.last_budget_change_at is not None
        and now - state.last_budget_change_at < cfg.increase_cooldown_seconds
    )

    if pressure is DBPressure.HIGH:
        if decrease_holdoff_active:
            reason = "database pressure high; decrease hold-off active"
        else:
            candidate = floor(cfg.decrease_factor * state.budget)
            reason = "database pressure high"
    elif wants_more:
        if increase_cooldown_active:
            reason = "admission pressure present; increase cooldown active"
        else:
            step = (
                cfg.additive_step
                if pressure is DBPressure.LOW
                else max(1, floor(cfg.additive_step / 2))
            )
            candidate = state.budget + step
            reason = (
                "admission pressure with database low"
                if pressure is DBPressure.LOW
                else "admission pressure with database medium"
            )

    unclamped = candidate
    budget = max(budget_floor, min(cfg.budget_cap, candidate))
    floor_driven = budget > state.budget and unclamped < budget_floor
    if floor_driven:
        reason = "replica floor raised budget"

    changed = budget != state.budget
    decreased = budget < state.budget

    next_state = DecisionState(
        budget=budget,
        db_high_streak=0 if changed else high_streak,
        db_low_streak=0 if changed else low_streak,
        wants_more_streak=0 if changed else wants_more_streak,
        last_budget_change_at=now if changed else state.last_budget_change_at,
        last_decrease_at=now if decreased else state.last_decrease_at,
    )

    return BudgetDecision(
        budget=budget,
        pressure=pressure,
        wants_more=wants_more,
        state=next_state,
        reason=reason,
        floor_driven=floor_driven,
    )
