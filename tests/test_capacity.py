import pytest

from controller.capacity import CapacityCalibration


def test_pilot_capacity_quantities_remain_distinct() -> None:
    profile = CapacityCalibration()

    assert profile.physical_budget_cap == 80
    assert profile.useful_concurrency_cap == 2
    assert profile.physical_budget_cap != profile.useful_concurrency_cap


def test_b3_and_b3b_pool_sizes() -> None:
    profile = CapacityCalibration()

    assert profile.b3_pool_size == 10
    assert profile.b3b_replica_safe_pool_size == 4
    assert profile.projected_physical_sessions(20, profile.b3b_replica_safe_pool_size) == 80
    assert profile.projected_physical_sessions(20, profile.b3_pool_size) == 200


def test_invalid_reserve_is_rejected() -> None:
    with pytest.raises(ValueError, match="reserved_connections"):
        CapacityCalibration(database_max_connections=100, reserved_connections=100)
