"""Pure B5 safe-mode state machine used by the failure-path pilot."""

from __future__ import annotations

from dataclasses import dataclass
from math import floor


@dataclass(frozen=True, slots=True)
class SafeModeConfig:
    budget_cap: int = 80
    max_replicas: int = 20
    min_pool_size: int = 1
    recovery_clear_intervals: int = 2
    recycle_after_seconds: float = 90.0

    @property
    def safe_pool(self) -> int:
        return max(self.min_pool_size, floor(self.budget_cap / self.max_replicas))


@dataclass(frozen=True, slots=True)
class SafeModeState:
    active: bool = False
    clear_streak: int = 0
    entered_at: float | None = None
    missing_ack_since: float | None = None


@dataclass(frozen=True, slots=True)
class SafeModeDecision:
    state: SafeModeState
    pool_target: int | None
    recycle: bool
    reason: str


def step_safe_mode(
    state: SafeModeState,
    cfg: SafeModeConfig,
    *,
    now: float,
    heartbeat_ok: bool,
    all_ready_acked: bool,
    acknowledged_total: int,
    db_high: bool,
) -> SafeModeDecision:
    unsafe = (not heartbeat_ok) or (not all_ready_acked) or acknowledged_total > cfg.budget_cap

    if not state.active and unsafe:
        missing_since = now if not all_ready_acked else None
        return SafeModeDecision(
            SafeModeState(True, 0, now, missing_since),
            cfg.safe_pool,
            False,
            "enter safe mode",
        )

    if not state.active:
        return SafeModeDecision(state, None, False, "normal")

    missing_since = state.missing_ack_since
    if not all_ready_acked and missing_since is None:
        missing_since = now
    elif all_ready_acked:
        missing_since = None

    recycle = missing_since is not None and now - missing_since >= cfg.recycle_after_seconds

    recovered_preconditions = (
        heartbeat_ok
        and all_ready_acked
        and acknowledged_total <= cfg.budget_cap
        and not db_high
    )
    clear_streak = state.clear_streak + 1 if recovered_preconditions else 0

    if clear_streak >= cfg.recovery_clear_intervals:
        return SafeModeDecision(
            SafeModeState(False, 0, None, None),
            None,
            recycle,
            "exit safe mode",
        )

    return SafeModeDecision(
        SafeModeState(True, clear_streak, state.entered_at, missing_since),
        cfg.safe_pool,
        recycle,
        "safe mode hold",
    )
