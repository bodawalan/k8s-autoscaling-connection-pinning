from controller.gate_decision import (
    GateConfig,
    GateObservation,
    GatePressure,
    GateState,
    step_gate,
)


def obs(
    *,
    active: int = 1,
    session_ratio: float = 0.1,
    query_ratio: float = 1.0,
    wait_ms: float = 0.0,
    p99_ms: float = 100.0,
    db_wait_fraction: float = 0.0,
) -> GateObservation:
    return GateObservation(
        active_concurrency=active,
        session_ratio=session_ratio,
        query_p95_ratio=query_ratio,
        admission_wait_p95_ms=wait_ms,
        operation_p99_ms=p99_ms,
        db_wait_fraction=db_wait_fraction,
    )


def test_high_pressure_decreases_then_respects_holdoff() -> None:
    cfg = GateConfig(db_high_persistence=1)
    high = obs(active=4, query_ratio=3.0, db_wait_fraction=0.50)

    first = step_gate(GateState(gate_limit=8), high, cfg, now=0)
    second = step_gate(first.state, high, cfg, now=10)
    third = step_gate(second.state, high, cfg, now=30)

    assert first.pressure is GatePressure.HIGH
    assert first.gate_limit == 6
    assert second.gate_limit == 6
    assert "hold-off" in second.reason
    assert third.gate_limit == 4


def test_low_and_medium_growth_have_different_steps() -> None:
    cfg = GateConfig(
        db_high_persistence=1,
        queue_persistence=1,
        increase_cooldown_seconds=0,
    )
    low = step_gate(
        GateState(gate_limit=2),
        obs(active=1, query_ratio=1.0, wait_ms=30, p99_ms=500),
        cfg,
        now=0,
    )
    medium = step_gate(
        GateState(gate_limit=2),
        obs(active=2, query_ratio=1.5, wait_ms=30, p99_ms=500),
        cfg,
        now=0,
    )

    assert low.pressure is GatePressure.LOW
    assert low.gate_limit == 4
    assert medium.pressure is GatePressure.MEDIUM
    assert medium.gate_limit == 3


def test_active_concurrency_above_gsat_is_not_db_high_by_itself() -> None:
    cfg = GateConfig(db_high_persistence=1)

    decision = step_gate(
        GateState(gate_limit=8),
        obs(active=8, query_ratio=1.0, db_wait_fraction=0.0),
        cfg,
        now=0,
    )

    assert decision.pressure is GatePressure.LOW
    assert decision.gate_limit == 8


def test_query_latency_alone_is_medium_and_allows_queue_recovery() -> None:
    cfg = GateConfig(
        db_high_persistence=1,
        queue_persistence=1,
        increase_cooldown_seconds=0,
    )

    decision = step_gate(
        GateState(gate_limit=3),
        obs(
            active=3,
            query_ratio=3.0,
            db_wait_fraction=0.0,
            wait_ms=50,
            p99_ms=600,
        ),
        cfg,
        now=0,
    )

    assert decision.pressure is GatePressure.MEDIUM
    assert decision.wants_more is True
    assert decision.gate_limit == 4
