import pytest

from controller.budget import BudgetPolicy


def test_pool_cap_shares_database_budget_across_replicas() -> None:
    policy = BudgetPolicy(database_max_connections=100, reserved_connections=20, max_pool_size=20)

    assert policy.pool_cap(2) == 20
    assert policy.pool_cap(5) == 16
    assert policy.pool_cap(10) == 8
    assert policy.projected_connections(10) == 80


def test_pool_cap_respects_configured_bounds() -> None:
    policy = BudgetPolicy(
        database_max_connections=100,
        reserved_connections=20,
        min_pool_size=2,
        max_pool_size=10,
    )

    assert policy.pool_cap(2) == 10
    assert policy.pool_cap(100) == 2


def test_pool_cap_rejects_zero_replicas() -> None:
    policy = BudgetPolicy(database_max_connections=100)

    with pytest.raises(ValueError, match="replicas"):
        policy.pool_cap(0)
