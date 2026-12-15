from controller.decision import (
    ControllerConfig,
    DBPressure,
    DecisionState,
    Observation,
    step_budget,
)


def observation(
    *,
    replicas: int = 4,
    db_cpu: float = 0.30,
    sessions: float = 0.30,
    query_ratio: float = 1.0,
    wait_ratio: float = 1.0,
    admission_wait_ms: float = 0.0,
    p99_ms: float = 100.0,
    admission_503_share: float = 0.0,
    timeouts: int = 0,
    connection_errors: int = 0,
) -> Observation:
    return Observation(
        replicas=replicas,
        db_cpu_fraction=db_cpu,
        session_ratio=sessions,
        query_p95_ratio=query_ratio,
        db_wait_ratio=wait_ratio,
        admission_wait_p95_ms=admission_wait_ms,
        successful_p99_ms=p99_ms,
        admission_503_share=admission_503_share,
        timeouts=timeouts,
        connection_errors=connection_errors,
    )


def test_queue_wait_is_not_database_pressure_and_low_gets_full_step() -> None:
    cfg = ControllerConfig(
        budget_cap=80,
        additive_step=4,
        increase_cooldown_seconds=0,
        db_high_persistence=1,
        queue_persistence=1,
    )

    decision = step_budget(
        DecisionState(budget=40),
        observation(admission_wait_ms=25, p99_ms=600),
        cfg,
        now=0,
    )

    assert decision.pressure is DBPressure.LOW
    assert decision.wants_more is True
    assert decision.budget == 44
    assert decision.state.db_low_streak == 0
    assert decision.state.wants_more_streak == 0


def test_medium_pressure_uses_half_increase_step() -> None:
    cfg = ControllerConfig(
        budget_cap=80,
        additive_step=4,
        increase_cooldown_seconds=0,
        db_high_persistence=1,
        queue_persistence=1,
    )

    decision = step_budget(
        DecisionState(budget=40),
        observation(
            db_cpu=0.70,
            sessions=0.70,
            query_ratio=1.50,
            wait_ratio=1.50,
            admission_wait_ms=25,
            p99_ms=600,
        ),
        cfg,
        now=0,
    )

    assert decision.pressure is DBPressure.MEDIUM
    assert decision.budget == 42


def test_queue_wait_below_threshold_does_not_request_more_budget() -> None:
    cfg = ControllerConfig(
        budget_cap=80,
        increase_cooldown_seconds=0,
        db_high_persistence=1,
        queue_persistence=1,
    )

    decision = step_budget(
        DecisionState(budget=40),
        observation(admission_wait_ms=10, p99_ms=600),
        cfg,
        now=0,
    )

    assert decision.wants_more is False
    assert decision.budget == 40


def test_decrease_holdoff_prevents_compounded_stale_cuts() -> None:
    cfg = ControllerConfig(
        budget_cap=80,
        decrease_factor=0.80,
        decrease_holdoff_seconds=30,
        db_high_persistence=1,
        queue_persistence=1,
    )
    high = observation(
        db_cpu=0.90,
        sessions=0.90,
        query_ratio=2.5,
        wait_ratio=2.5,
        admission_wait_ms=30,
        p99_ms=700,
    )

    first = step_budget(DecisionState(budget=60), high, cfg, now=0)
    second = step_budget(first.state, high, cfg, now=15)
    third = step_budget(second.state, high, cfg, now=30)

    assert first.budget == 48
    assert second.budget == 48
    assert "hold-off" in second.reason
    assert third.budget == 38


def test_replica_floor_can_raise_budget_and_is_marked_floor_driven() -> None:
    cfg = ControllerConfig(
        budget_cap=20,
        min_pool_size=2,
        decrease_factor=0.50,
        decrease_holdoff_seconds=30,
        db_high_persistence=1,
        queue_persistence=1,
    )
    state = DecisionState(budget=6, last_decrease_at=0)

    decision = step_budget(
        state,
        observation(
            replicas=5,
            db_cpu=0.95,
            sessions=0.95,
            query_ratio=3.0,
            wait_ratio=3.0,
            p99_ms=800,
        ),
        cfg,
        now=5,
    )

    assert decision.pressure is DBPressure.HIGH
    assert decision.budget == 10
    assert decision.floor_driven is True
    assert decision.reason == "replica floor raised budget"


def test_admission_503_share_uses_configured_threshold() -> None:
    cfg = ControllerConfig(
        budget_cap=80,
        increase_cooldown_seconds=0,
        db_high_persistence=1,
        queue_persistence=1,
        admission_503_share_threshold=0.005,
    )

    below = step_budget(
        DecisionState(budget=40),
        observation(admission_wait_ms=25, admission_503_share=0.004),
        cfg,
        now=0,
    )
    above = step_budget(
        DecisionState(budget=40),
        observation(admission_wait_ms=25, admission_503_share=0.006),
        cfg,
        now=0,
    )

    assert below.wants_more is False
    assert above.wants_more is True
