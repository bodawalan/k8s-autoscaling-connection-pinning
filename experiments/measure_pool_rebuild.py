"""Measure asyncpg physical-pool shrink/growth rebuild stalls for the B5 pilot.

This is a mechanism characterization, not a performance comparison.  It uses the
same PostgreSQL image and asyncpg implementation as the application and records
both drain time and total close/recreate time.  The shrink case deliberately
starts with all old-pool connections leased so the measured stall includes
in-flight drain, matching the controller contract's shrink ordering.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

import asyncpg


async def rebuild_once(dsn: str, old_max: int, new_max: int, hold_ms: int) -> dict[str, float | int | str]:
    pool = await asyncpg.create_pool(
        dsn=dsn,
        min_size=0,
        max_size=old_max,
        server_settings={"application_name": "b5-pool-rebuild-probe"},
    )

    acquired = [await pool.acquire() for _ in range(old_max)]

    async def hold_and_release(connection: asyncpg.Connection) -> None:
        try:
            await connection.execute("SELECT pg_sleep($1::double precision)", hold_ms / 1000.0)
        finally:
            await pool.release(connection)

    holders = [asyncio.create_task(hold_and_release(c)) for c in acquired]
    await asyncio.sleep(0.01)

    started = time.perf_counter()
    await pool.close()
    drained_at = time.perf_counter()
    await asyncio.gather(*holders)

    replacement = await asyncpg.create_pool(
        dsn=dsn,
        min_size=0,
        max_size=new_max,
        server_settings={"application_name": "b5-pool-rebuild-probe"},
    )
    async with replacement.acquire() as connection:
        await connection.fetchval("SELECT 1")
    acknowledged_at = time.perf_counter()
    await replacement.close()

    return {
        "transition": f"{old_max}->{new_max}",
        "old_max": old_max,
        "new_max": new_max,
        "inflight_hold_ms": hold_ms,
        "drain_ms": (drained_at - started) * 1000.0,
        "rebuild_ack_ms": (acknowledged_at - started) * 1000.0,
    }


async def run(args: argparse.Namespace) -> dict[str, object]:
    shrink = await rebuild_once(args.dsn, 4, 2, args.hold_ms)
    growth = await rebuild_once(args.dsn, 2, 4, args.hold_ms)
    return {
        "purpose": "B5 physical-pool rebuild mechanism characterization",
        "guardrail": "Not a B3b-vs-B5 performance result.",
        "shrink": shrink,
        "growth": growth,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--hold-ms", type=int, default=200)
    parser.add_argument("--output", type=Path, default=Path("results/b5-pool-rebuild/measurement.json"))
    args = parser.parse_args()
    result = asyncio.run(run(args))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
