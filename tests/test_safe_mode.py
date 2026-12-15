from controller.safe_mode import SafeModeConfig, SafeModeState, step_safe_mode


def test_heartbeat_loss_enters_safe_mode_and_targets_replica_safe_pool() -> None:
    cfg = SafeModeConfig()
    d = step_safe_mode(
        SafeModeState(), cfg, now=0, heartbeat_ok=False,
        all_ready_acked=True, acknowledged_total=24, db_high=False,
    )
    assert d.state.active
    assert d.pool_target == 4
    assert not d.recycle


def test_recovery_requires_two_clear_intervals() -> None:
    cfg = SafeModeConfig()
    state = SafeModeState(active=True, entered_at=0)
    first = step_safe_mode(
        state, cfg, now=10, heartbeat_ok=True,
        all_ready_acked=True, acknowledged_total=24, db_high=False,
    )
    second = step_safe_mode(
        first.state, cfg, now=15, heartbeat_ok=True,
        all_ready_acked=True, acknowledged_total=24, db_high=False,
    )
    assert first.state.active
    assert first.state.clear_streak == 1
    assert not second.state.active
    assert second.reason == "exit safe mode"


def test_db_high_resets_recovery_streak() -> None:
    cfg = SafeModeConfig()
    state = SafeModeState(active=True, clear_streak=1, entered_at=0)
    d = step_safe_mode(
        state, cfg, now=15, heartbeat_ok=True,
        all_ready_acked=True, acknowledged_total=24, db_high=True,
    )
    assert d.state.active
    assert d.state.clear_streak == 0


def test_missing_ack_requests_recycle_only_after_90_seconds() -> None:
    cfg = SafeModeConfig()
    state = SafeModeState(active=True, entered_at=0, missing_ack_since=0)
    before = step_safe_mode(
        state, cfg, now=89.9, heartbeat_ok=True,
        all_ready_acked=False, acknowledged_total=20, db_high=False,
    )
    after = step_safe_mode(
        before.state, cfg, now=90.0, heartbeat_ok=True,
        all_ready_acked=False, acknowledged_total=20, db_high=False,
    )
    assert not before.recycle
    assert after.recycle


def test_budget_violation_enters_safe_mode() -> None:
    cfg = SafeModeConfig()
    d = step_safe_mode(
        SafeModeState(), cfg, now=0, heartbeat_ok=True,
        all_ready_acked=True, acknowledged_total=81, db_high=False,
    )
    assert d.state.active
    assert d.pool_target == 4
