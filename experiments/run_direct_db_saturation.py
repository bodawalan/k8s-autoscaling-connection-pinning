"""Run a direct PostgreSQL concurrency sweep without HTTP/FastAPI in the hot path."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import asyncpg

READ_SQL = """
SELECT
    COUNT(*) AS row_count,
    SUM(balance) AS balance_sum,
    MAX(version) AS max_version,
    SUM(LENGTH(payload)) AS payload_bytes
FROM calibration_accounts
WHERE shard_key = $1
"""

WRITE_SQL = """
UPDATE calibration_accounts
SET balance = balance + 1,
    version = version + 1,
    updated_at = NOW()
WHERE id = $1
RETURNING version
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    index = (len(ordered) - 1) * q
    lower = math.floor(index)
    upper = math.ceil(index)
    if lower == upper:
        return ordered[lower]
    weight = index - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def latency_summary(values: list[float]) -> dict[str, float]:
    return {
        "count": float(len(values)),
        "avg_ms": statistics.fmean(values) if values else 0.0,
        "p50_ms": percentile(values, 0.50),
        "p95_ms": percentile(values, 0.95),
        "p99_ms": percentile(values, 0.99),
        "max_ms": max(values, default=0.0),
    }


async def run_operation(
    connection: asyncpg.Connection,
    *,
    key: int,
    write: bool,
) -> float:
    started = time.perf_counter()
    if write:
        await connection.fetchval(WRITE_SQL, key)
    else:
        await connection.fetchrow(READ_SQL, key % 100)
    return (time.perf_counter() - started) * 1000.0


async def monitor_database(
    dsn: str,
    *,
    stop: asyncio.Event,
    samples: list[dict[str, Any]],
    interval_seconds: float = 1.0,
) -> None:
    connection = await asyncpg.connect(
        dsn,
        server_settings={"application_name": "direct-monitor"},
    )
    try:
        while not stop.is_set():
            activity = await connection.fetch(
                """
                SELECT
                    state,
                    COALESCE(wait_event_type, 'CPU') AS wait_type,
                    COUNT(*) AS count
                FROM pg_stat_activity
                WHERE datname = current_database()
                  AND application_name LIKE 'direct-worker-%'
                GROUP BY state, COALESCE(wait_event_type, 'CPU')
                ORDER BY state, wait_type
                """
            )
            database = await connection.fetchrow(
                """
                SELECT
                    xact_commit,
                    xact_rollback,
                    blks_read,
                    blks_hit,
                    tup_returned,
                    tup_fetched,
                    tup_updated,
                    deadlocks
                FROM pg_stat_database
                WHERE datname = current_database()
                """
            )
            samples.append(
                {
                    "timestamp": utc_now(),
                    "activity": [dict(row) for row in activity],
                    "database": dict(database) if database else {},
                }
            )
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
            except TimeoutError:
                pass
    finally:
        await connection.close()


async def run_stage(
    dsn: str,
    *,
    concurrency: int,
    warmup_seconds: int,
    measure_seconds: int,
    row_count: int,
) -> dict[str, Any]:
    connections = [
        await asyncpg.connect(
            dsn,
            server_settings={"application_name": f"direct-worker-{index:03d}"},
        )
        for index in range(concurrency)
    ]

    async def warm_worker(worker_id: int, connection: asyncpg.Connection) -> None:
        deadline = time.monotonic() + warmup_seconds
        sequence = worker_id
        while time.monotonic() < deadline:
            sequence += 1
            key = ((sequence * 7919) + (worker_id * 104729)) % row_count + 1
            write = sequence % 10 == 0
            try:
                await run_operation(connection, key=key, write=write)
            except (asyncpg.PostgresError, OSError, TimeoutError):
                pass

    await asyncio.gather(
        *(warm_worker(index, connection) for index, connection in enumerate(connections))
    )

    all_latencies: list[float] = []
    read_latencies: list[float] = []
    write_latencies: list[float] = []
    errors: Counter[str] = Counter()
    monitor_samples: list[dict[str, Any]] = []
    monitor_stop = asyncio.Event()
    started_at = utc_now()
    started = time.perf_counter()
    deadline = time.monotonic() + measure_seconds

    async def measure_worker(worker_id: int, connection: asyncpg.Connection) -> None:
        sequence = worker_id * 1_000_003
        while time.monotonic() < deadline:
            sequence += 1
            key = ((sequence * 7919) + (worker_id * 104729)) % row_count + 1
            write = sequence % 10 == 0
            try:
                elapsed = await run_operation(connection, key=key, write=write)
                all_latencies.append(elapsed)
                if write:
                    write_latencies.append(elapsed)
                else:
                    read_latencies.append(elapsed)
            except Exception as exc:  # preserve error class, not message/data
                errors[type(exc).__name__] += 1

    monitor_task = asyncio.create_task(
        monitor_database(dsn, stop=monitor_stop, samples=monitor_samples)
    )
    await asyncio.gather(
        *(measure_worker(index, connection) for index, connection in enumerate(connections))
    )
    elapsed_seconds = time.perf_counter() - started
    monitor_stop.set()
    await monitor_task
    finished_at = utc_now()

    for connection in connections:
        await connection.close()

    successful = len(all_latencies)
    failed = sum(errors.values())
    attempts = successful + failed

    wait_counts: Counter[str] = Counter()
    max_active = 0
    max_sessions = 0
    for sample in monitor_samples:
        active = 0
        total = 0
        for row in sample["activity"]:
            count = int(row["count"])
            total += count
            if row["state"] == "active":
                active += count
            wait_counts[str(row["wait_type"])] += count
        max_active = max(max_active, active)
        max_sessions = max(max_sessions, total)

    return {
        "concurrency": concurrency,
        "warmup_seconds": warmup_seconds,
        "measure_seconds": measure_seconds,
        "started_at": started_at,
        "finished_at": finished_at,
        "elapsed_seconds": elapsed_seconds,
        "successful_operations": successful,
        "failed_operations": failed,
        "failure_rate": failed / attempts if attempts else 0.0,
        "throughput_ops_per_second": successful / elapsed_seconds if elapsed_seconds else 0.0,
        "latency": latency_summary(all_latencies),
        "read_latency": latency_summary(read_latencies),
        "write_latency": latency_summary(write_latencies),
        "max_active_sessions": max_active,
        "max_worker_sessions": max_sessions,
        "wait_sample_counts": dict(sorted(wait_counts.items())),
        "monitor_samples": monitor_samples,
        "errors": dict(sorted(errors.items())),
    }


async def async_main(args: argparse.Namespace) -> int:
    points = [int(value) for value in args.concurrency.split(",") if value.strip()]
    if not points or any(value < 1 for value in points):
        raise SystemExit("concurrency points must be positive integers")

    result: dict[str, Any] = {
        "started_at": utc_now(),
        "dsn_target": "postgres service / experiment database",
        "row_count": args.row_count,
        "read_fraction": 0.90,
        "write_fraction": 0.10,
        "concurrency_points": points,
        "stages": [],
    }

    for concurrency in points:
        print(f"=== direct DB concurrency {concurrency} ===", flush=True)
        stage = await run_stage(
            args.dsn,
            concurrency=concurrency,
            warmup_seconds=args.warmup_seconds,
            measure_seconds=args.measure_seconds,
            row_count=args.row_count,
        )
        result["stages"].append(stage)
        print(
            json.dumps(
                {
                    "concurrency": concurrency,
                    "throughput_ops_per_second": stage["throughput_ops_per_second"],
                    "p95_ms": stage["latency"]["p95_ms"],
                    "p99_ms": stage["latency"]["p99_ms"],
                    "failure_rate": stage["failure_rate"],
                    "max_active_sessions": stage["max_active_sessions"],
                },
                sort_keys=True,
            ),
            flush=True,
        )
        await asyncio.sleep(args.between_stage_seconds)

    result["finished_at"] = utc_now()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(args.output, flush=True)
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dsn",
        default="postgresql://postgres:postgres@postgres:5432/experiment",
    )
    parser.add_argument("--concurrency", default="4,8,12,16,24,32,48,64,80")
    parser.add_argument("--warmup-seconds", type=int, default=15)
    parser.add_argument("--measure-seconds", type=int, default=45)
    parser.add_argument("--between-stage-seconds", type=int, default=5)
    parser.add_argument("--row-count", type=int, default=100000)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("/results/direct-db-saturation.json"),
    )
    return parser.parse_args()


def main() -> int:
    return asyncio.run(async_main(parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
