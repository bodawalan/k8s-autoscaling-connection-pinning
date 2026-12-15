"""Run a fixed-replica PostgreSQL concurrency sweep for pilot calibration."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path


def run(command: list[str], *, env: dict[str, str] | None = None) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True, env=env)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", default="db-aware-autoscaling")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--replicas", type=int, default=4)
    parser.add_argument("--pool-sizes", default="2,4,6,8,10,12,15,20")
    parser.add_argument("--warmup-seconds", type=int, default=20)
    parser.add_argument("--measure-seconds", type=int, default=60)
    parser.add_argument("--row-count", type=int, default=100000)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    pool_sizes = [int(value) for value in args.pool_sizes.split(",") if value.strip()]
    if not pool_sizes or any(value < 1 for value in pool_sizes):
        raise SystemExit("pool sizes must be positive integers")

    run(["kubectl", "-n", args.namespace, "scale", "deployment/app", f"--replicas={args.replicas}"])
    run(
        [
            "kubectl",
            "-n",
            args.namespace,
            "rollout",
            "status",
            "deployment/app",
            "--timeout=180s",
        ]
    )

    for per_pod_pool in pool_sizes:
        total_concurrency = args.replicas * per_pod_pool
        vus = max(40, total_concurrency * 3)
        print(
            f"\n=== total DB concurrency {total_concurrency} "
            f"({args.replicas} pods x {per_pod_pool}) ===",
            flush=True,
        )

        run(
            [
                "kubectl",
                "-n",
                args.namespace,
                "set",
                "env",
                "deployment/app",
                f"APP_DATABASE_POOL_MAX_SIZE={per_pod_pool}",
            ]
        )
        run(
            [
                "kubectl",
                "-n",
                args.namespace,
                "rollout",
                "status",
                "deployment/app",
                "--timeout=180s",
            ]
        )
        time.sleep(5)

        warm_env = os.environ.copy()
        warm_env.update(
            {
                "BASE_URL": args.base_url,
                "VUS": str(vus),
                "DURATION": f"{args.warmup_seconds}s",
                "ROW_COUNT": str(args.row_count),
            }
        )
        run(
            ["k6", "run", "--quiet", "workloads/k6/db-calibration.js"],
            env=warm_env,
        )
        time.sleep(3)

        label = f"dbsat-c{total_concurrency}"
        run(
            [
                sys.executable,
                "experiments/run_experiment.py",
                "db-calibration",
                "--label",
                label,
                "--base-url",
                args.base_url,
                "--sample-interval",
                "2",
                "--env",
                f"VUS={vus}",
                "--env",
                f"DURATION={args.measure_seconds}s",
                "--env",
                f"MEASURE_SECONDS={args.measure_seconds}",
                "--env",
                f"ROW_COUNT={args.row_count}",
                "--env",
                f"POOL_MAX={per_pod_pool}",
                "--env",
                f"FIXED_REPLICAS={args.replicas}",
                "--env",
                f"TOTAL_DB_CONCURRENCY={total_concurrency}",
            ]
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
