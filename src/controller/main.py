from __future__ import annotations

import argparse
import json

from .budget import BudgetPolicy
from .capacity import CapacityCalibration


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compute database-aware capacity profiles")
    parser.add_argument("--replicas", type=int, required=True)
    parser.add_argument("--database-max-connections", type=int, default=100)
    parser.add_argument("--reserved-connections", type=int, default=20)
    parser.add_argument("--useful-concurrency-cap", type=int, default=2)
    parser.add_argument("--max-replicas", type=int, default=20)
    parser.add_argument("--offline-tuned-pool-size", type=int, default=10)
    parser.add_argument("--min-pool-size", type=int, default=1)
    parser.add_argument("--max-pool-size", type=int, default=20)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    physical = BudgetPolicy(
        database_max_connections=args.database_max_connections,
        reserved_connections=args.reserved_connections,
        min_pool_size=args.min_pool_size,
        max_pool_size=args.max_pool_size,
    )
    calibrated = CapacityCalibration(
        database_max_connections=args.database_max_connections,
        reserved_connections=args.reserved_connections,
        useful_concurrency_cap=args.useful_concurrency_cap,
        max_replicas=args.max_replicas,
        offline_tuned_pool_size=args.offline_tuned_pool_size,
        min_pool_size=args.min_pool_size,
    )
    cap = physical.pool_cap(args.replicas)
    print(
        json.dumps(
            {
                "replicas": args.replicas,
                "physical_budget_cap": calibrated.physical_budget_cap,
                "useful_active_concurrency_cap": calibrated.useful_concurrency_cap,
                "adaptive_per_pod_pool_cap": cap,
                "projected_connections": args.replicas * cap,
                "b3_offline_fixed_pool_size": calibrated.b3_pool_size,
                "b3b_replica_safe_pool_size": calibrated.b3b_replica_safe_pool_size,
                "max_replicas": calibrated.max_replicas,
            }
        )
    )


if __name__ == "__main__":
    main()
