from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Any, AsyncIterator

import asyncpg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .gate_decision import GateConfig, GateObservation, GateState, step_gate


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    index = (len(ordered) - 1) * q
    low = int(index)
    high = min(low + 1, len(ordered) - 1)
    weight = index - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


class GlobalGate:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.active = 0
        self.waiting = 0
        self.tokens: dict[str, float] = {}
        self._condition = asyncio.Condition()

    async def acquire(self) -> tuple[str, float]:
        started = time.perf_counter()
        async with self._condition:
            self.waiting += 1
            try:
                while self.active >= self.limit:
                    await self._condition.wait()
                token = uuid.uuid4().hex
                self.active += 1
                self.tokens[token] = time.monotonic()
            finally:
                self.waiting -= 1
        return token, (time.perf_counter() - started) * 1000.0

    async def release(self, token: str) -> bool:
        async with self._condition:
            if token not in self.tokens:
                return False
            self.tokens.pop(token, None)
            self.active = max(0, self.active - 1)
            self._condition.notify_all()
            return True

    async def set_limit(self, limit: int) -> None:
        async with self._condition:
            self.limit = limit
            self._condition.notify_all()

    async def expire(self, max_age_seconds: float) -> int:
        now = time.monotonic()
        async with self._condition:
            expired = [token for token, created in self.tokens.items() if now - created >= max_age_seconds]
            for token in expired:
                self.tokens.pop(token, None)
                self.active = max(0, self.active - 1)
            if expired:
                self._condition.notify_all()
            return len(expired)


class ReleasePayload(BaseModel):
    token: str
    query_ms: float
    operation_ms: float
    success: bool


class ControllerRuntime:
    def __init__(self) -> None:
        self.database_url = os.getenv("B5_DATABASE_URL", "postgresql://postgres:postgres@postgres:5432/experiment")
        self.physical_budget_cap = int(os.getenv("B5_PHYSICAL_BUDGET_CAP", "80"))
        self.query_baseline_p95_ms = float(os.getenv("B5_QUERY_BASELINE_P95_MS", "3.66"))
        self.control_interval_seconds = float(os.getenv("B5_CONTROL_INTERVAL_SECONDS", "5"))
        self.window_seconds = float(os.getenv("B5_WINDOW_SECONDS", "20"))
        self.lease_timeout_seconds = float(os.getenv("B5_LEASE_TIMEOUT_SECONDS", "10"))
        self.admission_timeout_seconds = float(os.getenv("B5_ADMISSION_TIMEOUT_SECONDS", "0.4"))
        self.config = GateConfig(
            gate_min=int(os.getenv("B5_GATE_MIN", "1")), gate_max=int(os.getenv("B5_GATE_MAX", "8")),
            useful_concurrency=int(os.getenv("B5_USEFUL_CONCURRENCY", "2")), additive_step=int(os.getenv("B5_ADDITIVE_STEP", "2")),
            decrease_factor=float(os.getenv("B5_DECREASE_FACTOR", "0.75")),
            increase_cooldown_seconds=float(os.getenv("B5_INCREASE_COOLDOWN_SECONDS", "45")),
            decrease_holdoff_seconds=float(os.getenv("B5_DECREASE_HOLDOFF_SECONDS", "30")),
            db_high_persistence=int(os.getenv("B5_DB_HIGH_PERSISTENCE", "2")), queue_persistence=int(os.getenv("B5_QUEUE_PERSISTENCE", "2")),
            admission_wait_up_ms=float(os.getenv("B5_ADMISSION_WAIT_UP_MS", "20")), slo_ms=float(os.getenv("B5_SLO_MS", "400")),
            db_wait_high_fraction=float(os.getenv("B5_DB_WAIT_HIGH_FRACTION", "0.25")),
            db_wait_low_fraction=float(os.getenv("B5_DB_WAIT_LOW_FRACTION", "0.05")),
        )
        initial = int(os.getenv("B5_INITIAL_GATE", str(self.config.gate_max)))
        self.state = GateState(gate_limit=max(self.config.gate_min, min(self.config.gate_max, initial)))
        self.gate = GlobalGate(self.state.gate_limit)
        self.pool: asyncpg.Pool | None = None
        self.query_samples: deque[tuple[float, float]] = deque()
        self.operation_samples: deque[tuple[float, float]] = deque()
        self.wait_samples: deque[tuple[float, float]] = deque()
        self.error_samples: deque[float] = deque()
        self.rejection_samples: deque[float] = deque()
        self.history: deque[dict[str, Any]] = deque(maxlen=500)
        self.task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self.pool = await asyncpg.create_pool(dsn=self.database_url, min_size=1, max_size=2, server_settings={"application_name": "b5-controller"})
        self.task = asyncio.create_task(self.control_loop())

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        if self.pool:
            await self.pool.close()

    def _trim(self) -> None:
        cutoff = time.monotonic() - self.window_seconds
        for samples in (self.query_samples, self.operation_samples, self.wait_samples):
            while samples and samples[0][0] < cutoff:
                samples.popleft()
        for samples in (self.error_samples, self.rejection_samples):
            while samples and samples[0] < cutoff:
                samples.popleft()

    async def record_release(self, payload: ReleasePayload) -> None:
        now = time.monotonic()
        self.query_samples.append((now, payload.query_ms))
        self.operation_samples.append((now, payload.operation_ms))
        if not payload.success:
            self.error_samples.append(now)

    async def database_snapshot(self) -> tuple[int, int, int]:
        if self.pool is None:
            return 0, 0, 0
        async with self.pool.acquire() as connection:
            row = await connection.fetchrow("""
                SELECT count(*) FILTER (
                           WHERE application_name LIKE 'app-%'
                              OR application_name LIKE 'db-aware-service%'
                       ) AS total,
                       count(*) FILTER (
                           WHERE (application_name LIKE 'app-%'
                              OR application_name LIKE 'db-aware-service%')
                             AND state = 'active'
                       ) AS active,
                       count(*) FILTER (
                           WHERE (application_name LIKE 'app-%'
                              OR application_name LIKE 'db-aware-service%')
                             AND state = 'active'
                             AND wait_event_type IS NOT NULL
                       ) AS waiting
                FROM pg_stat_activity WHERE datname = current_database()
            """)
        return (
            int(row["total"] or 0),
            int(row["active"] or 0),
            int(row["waiting"] or 0),
        )

    async def control_once(self) -> dict[str, Any]:
        expired = await self.gate.expire(self.lease_timeout_seconds)
        self._trim()
        total_sessions, active_sessions, waiting_sessions = await self.database_snapshot()
        query_p95 = percentile([v for _, v in self.query_samples], 0.95)
        operation_p99 = percentile([v for _, v in self.operation_samples], 0.99)
        wait_p95 = percentile([v for _, v in self.wait_samples], 0.95)
        observation = GateObservation(
            active_concurrency=self.gate.active,
            session_ratio=total_sessions / self.physical_budget_cap,
            query_p95_ratio=query_p95 / self.query_baseline_p95_ms if self.query_baseline_p95_ms > 0 else 1.0,
            admission_wait_p95_ms=wait_p95,
            operation_p99_ms=operation_p99,
            db_wait_fraction=(waiting_sessions / active_sessions if active_sessions else 0.0),
            errors=len(self.error_samples),
            admission_rejections=len(self.rejection_samples),
        )
        before = self.state.gate_limit
        decision = step_gate(self.state, observation, self.config, now=time.monotonic())
        self.state = decision.state
        if decision.gate_limit != before:
            await self.gate.set_limit(decision.gate_limit)
        record = {
            "event": "b5_decision", "timestamp": time.time(), "before": before, "gate_limit": decision.gate_limit,
            "pressure": decision.pressure.value, "wants_more": decision.wants_more, "reason": decision.reason,
            "active_gate": self.gate.active, "waiting": self.gate.waiting, "total_sessions": total_sessions,
            "active_db_sessions": active_sessions, "waiting_db_sessions": waiting_sessions,
            "db_wait_fraction": observation.db_wait_fraction,
            "query_p95_ms": query_p95, "query_p95_ratio": observation.query_p95_ratio,
            "admission_wait_p95_ms": wait_p95, "operation_p99_ms": operation_p99, "errors": observation.errors,
            "admission_rejections": observation.admission_rejections, "expired_leases": expired,
        }
        self.history.append(record)
        print("B5_DECISION " + json.dumps(record, sort_keys=True), flush=True)
        return record

    async def control_loop(self) -> None:
        while True:
            try:
                await self.control_once()
            except Exception as exc:
                print("B5_CONTROLLER_ERROR " + json.dumps({"type": type(exc).__name__, "message": str(exc)}), flush=True)
            await asyncio.sleep(self.control_interval_seconds)


runtime = ControllerRuntime()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await runtime.start()
    try:
        yield
    finally:
        await runtime.close()


app = FastAPI(title="B5 admission controller", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/lease/acquire")
async def acquire() -> dict[str, Any]:
    started = time.monotonic()
    try:
        token, wait_ms = await asyncio.wait_for(runtime.gate.acquire(), timeout=runtime.admission_timeout_seconds)
    except TimeoutError as exc:
        wait_ms = (time.monotonic() - started) * 1000.0
        now = time.monotonic()
        runtime.wait_samples.append((now, wait_ms))
        runtime.rejection_samples.append(now)
        raise HTTPException(status_code=503, detail="database admission timeout") from exc
    runtime.wait_samples.append((time.monotonic(), wait_ms))
    return {"token": token, "wait_ms": wait_ms, "gate_limit": runtime.gate.limit, "active": runtime.gate.active}


@app.post("/lease/release")
async def release(payload: ReleasePayload) -> dict[str, Any]:
    released = await runtime.gate.release(payload.token)
    if not released:
        raise HTTPException(status_code=409, detail="unknown or expired lease")
    await runtime.record_release(payload)
    return {"released": True}


@app.get("/control/state")
async def state() -> dict[str, Any]:
    return {"gate_limit": runtime.gate.limit, "active": runtime.gate.active, "waiting": runtime.gate.waiting, "decision_state": asdict(runtime.state), "config": asdict(runtime.config), "history": list(runtime.history)}
