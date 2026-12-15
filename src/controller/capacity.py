from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True, slots=True)
class CapacityCalibration:
    """Frozen pilot capacity quantities derived before baseline comparison.

    physical_budget_cap protects PostgreSQL from connection exhaustion.
    useful_concurrency_cap is the calibrated active-query concurrency that
    reaches at least 95% of peak median throughput for the pilot workload.
    They are intentionally distinct quantities.
    """

    database_max_connections: int = 100
    reserved_connections: int = 20
    useful_concurrency_cap: int = 2
    max_replicas: int = 20
    offline_tuned_pool_size: int = 10
    min_pool_size: int = 1

    def __post_init__(self) -> None:
        if self.database_max_connections < 1:
            raise ValueError("database_max_connections must be positive")
        if not 0 <= self.reserved_connections < self.database_max_connections:
            raise ValueError("reserved_connections must be below database_max_connections")
        if self.useful_concurrency_cap < 1:
            raise ValueError("useful_concurrency_cap must be positive")
        if self.max_replicas < 1:
            raise ValueError("max_replicas must be positive")
        if self.offline_tuned_pool_size < 1:
            raise ValueError("offline_tuned_pool_size must be positive")
        if self.min_pool_size < 1:
            raise ValueError("min_pool_size must be positive")

    @property
    def physical_budget_cap(self) -> int:
        return self.database_max_connections - self.reserved_connections

    @property
    def b3_pool_size(self) -> int:
        return min(self.offline_tuned_pool_size, self.physical_budget_cap)

    @property
    def b3b_replica_safe_pool_size(self) -> int:
        share = math.floor(self.physical_budget_cap / self.max_replicas)
        if share < self.min_pool_size:
            raise ValueError("physical budget cannot support the configured replica floor")
        return share

    def projected_physical_sessions(self, replicas: int, per_pod_pool: int) -> int:
        if replicas < 1:
            raise ValueError("replicas must be at least 1")
        if per_pod_pool < 1:
            raise ValueError("per_pod_pool must be positive")
        return replicas * per_pod_pool
