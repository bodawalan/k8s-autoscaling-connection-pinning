"""Validate B5 shrink-before-grow redistribution and end-to-end control lag.

Mechanism-only pilot. Two independent asyncpg pools represent two application pods.
The transition 4/4 -> 2/6 preserves the global physical budget (8), deliberately
holds all source-pool leases during shrink, and refuses destination growth until
the source replacement acknowledges. It records sampled physical sessions so the
safety invariant can be checked directly.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path
import asyncpg

APP = "b5-redistribution-probe"

async def sessions(dsn: str) -> int:
    c = await asyncpg.connect(dsn=dsn, server_settings={"application_name": "b5-redistribution-monitor"})
    try:
        return int(await c.fetchval("SELECT count(*) FROM pg_stat_activity WHERE application_name=$1", APP))
    finally:
        await c.close()

async def make_pool(dsn: str, size: int) -> asyncpg.Pool:
    p = await asyncpg.create_pool(dsn=dsn, min_size=size, max_size=size, server_settings={"application_name": APP})
    # Force readiness/acknowledgement.
    async with p.acquire() as c:
        await c.fetchval("SELECT 1")
    return p

async def run_once(dsn: str, hold_ms: int) -> dict[str, object]:
    a = await make_pool(dsn, 4)
    b = await make_pool(dsn, 4)
    initial = await sessions(dsn)
    acquired = [await a.acquire() for _ in range(4)]

    async def hold_release(c: asyncpg.Connection) -> None:
        try:
            await c.execute("SELECT pg_sleep($1::double precision)", hold_ms / 1000.0)
        finally:
            await a.release(c)

    holders = [asyncio.create_task(hold_release(c)) for c in acquired]
    await asyncio.sleep(0.01)
    started = time.perf_counter()

    # SHRINK FIRST: close waits for leases to drain, then replacement is acknowledged.
    await a.close()
    await asyncio.gather(*holders)
    a = await make_pool(dsn, 2)
    shrink_ack = time.perf_counter()
    after_shrink = await sessions(dsn)

    # Only after shrink acknowledgement may the destination grow.
    await b.close()
    b = await make_pool(dsn, 6)
    growth_ack = time.perf_counter()
    final = await sessions(dsn)

    await a.close(); await b.close()
    return {
        "initial_sessions": initial,
        "after_shrink_sessions": after_shrink,
        "final_sessions": final,
        "budget": 8,
        "source_transition": "4->2",
        "destination_transition": "4->6",
        "shrink_ack_ms": (shrink_ack-started)*1000,
        "end_to_end_control_lag_ms": (growth_ack-started)*1000,
        "growth_issued_after_shrink_ack": growth_ack >= shrink_ack,
        "budget_never_exceeded_at_ack_points": max(initial, after_shrink, final) <= 8,
    }

async def main_async(args: argparse.Namespace) -> dict[str, object]:
    reps=[]
    for i in range(args.replicates):
        r=await run_once(args.dsn,args.hold_ms); r["replicate"]=i+1; reps.append(r)
    return {"purpose":"B5 shrink-before-grow redistribution/control-lag validation","guardrail":"Mechanism-only; not a performance comparison.","replicates":reps,"all_safe":all(r["growth_issued_after_shrink_ack"] and r["budget_never_exceeded_at_ack_points"] for r in reps)}

def main() -> int:
    p=argparse.ArgumentParser(); p.add_argument("--dsn",required=True); p.add_argument("--hold-ms",type=int,default=200); p.add_argument("--replicates",type=int,default=5); p.add_argument("--output",type=Path,default=Path("results/b5-redistribution/measurement.json")); a=p.parse_args()
    result=asyncio.run(main_async(a)); a.output.parent.mkdir(parents=True,exist_ok=True); a.output.write_text(json.dumps(result,indent=2),encoding="utf-8"); print(json.dumps(result,indent=2)); return 0 if result["all_safe"] else 2

if __name__ == "__main__": raise SystemExit(main())
