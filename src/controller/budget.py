from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True, slots=True)
class BudgetPolicy:
    """Compute a per-pod pool cap from one database-wide connection budget."""

    database_max_connections: int
    reserved_connections: int = 20
    min_pool_size: int = 1
    max_pool_size: int = 20

    @property
    def application_budget(self) -> int:
        return max(0, self.database_max_connections - self.reserved_connections)

    def pool_cap(self, replicas: int) -> int:
        if replicas < 1:
            raise ValueError("replicas must be at least 1")
        share = math.floor(self.application_budget / replicas)
        return max(self.min_pool_size, min(self.max_pool_size, share))

    def projected_connections(self, replicas: int) -> int:
        return replicas * self.pool_cap(replicas)
