from __future__ import annotations

import asyncio
import hashlib
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator

import asyncpg
from fastapi import FastAPI, HTTPException, Query, Response, status

from .admission import AdmissionClient, AdmissionUnavailable
from .database import Database
from .metrics import install_metrics, observe_admission_wait
from .settings import get_settings


def _burn_cpu(cpu_ms: int) -> None:
    """Consume a controlled amount of application CPU for the HPA pilot."""

    deadline = time.perf_counter() + (cpu_ms / 1000.0)
    payload = b"k8s-db-aware-autoscaling"
    while time.perf_counter() < deadline:
        payload = hashlib.sha256(payload).digest()


async def _connect_database_with_retry(database: Database) -> None:
    settings = database.settings
    deadline = time.monotonic() + settings.database_startup_retry_seconds

    while True:
        try:
            await database.connect()
            await database.ensure_schema()
            return
        except (asyncpg.PostgresError, OSError, TimeoutError):
            await database.close()
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(settings.database_startup_retry_interval_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    database = Database(settings)
    app.state.settings = settings
    app.state.database = database
    app.state.admission = (
        AdmissionClient(
            settings.admission_controller_url,
            timeout_seconds=settings.admission_request_timeout_seconds,
        )
        if settings.admission_controller_url
        else None
    )
    await _connect_database_with_retry(database)
    try:
        yield
    finally:
        if app.state.admission is not None:
            await app.state.admission.close()
        await database.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=f"{settings.service_name} service", version="0.1.0", lifespan=lifespan)
    install_metrics(app)

    @app.get("/health/live", tags=["health"])
    async def liveness() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", tags=["health"])
    async def readiness() -> dict[str, str]:
        return {"status": "ready", "pod": settings.pod_name}

    @app.get("/health/db", tags=["health"])
    async def database_health() -> dict[str, str]:
        if not await app.state.database.ping():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="database unavailable",
            )
        return {"status": "ready", "pod": settings.pod_name}

    @app.get("/work/db-hold", tags=["workload"])
    async def db_hold(
        response: Response,
        hold_ms: int = Query(default=100, ge=0, le=5000),
        cpu_ms: int = Query(default=2, ge=0, le=100),
    ) -> dict[str, int | str]:
        if cpu_ms:
            await asyncio.to_thread(_burn_cpu, cpu_ms)
        await app.state.database.hold_connection(hold_ms)
        response.headers["X-Pod-Name"] = settings.pod_name
        return {"hold_ms": hold_ms, "cpu_ms": cpu_ms, "pod": settings.pod_name}

    @app.get("/work/calibration", tags=["workload"])
    async def calibration(
        response: Response,
        key: int = Query(ge=1, le=100000),
        write: bool = Query(default=False),
        cpu_ms: int = Query(default=0, ge=0, le=100),
    ) -> dict[str, int | float | bool | str]:
        if cpu_ms:
            await asyncio.to_thread(_burn_cpu, cpu_ms)

        lease = None
        admission_wait_ms = 0.0
        operation_started = time.perf_counter()
        success = False
        query_ms = 0.0
        try:
            if app.state.admission is not None:
                try:
                    lease = await app.state.admission.acquire()
                except AdmissionUnavailable as exc:
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail="database admission controller unavailable",
                    ) from exc
                admission_wait_ms = lease.wait_ms
                observe_admission_wait(admission_wait_ms)

            acquire_ms, query_ms = await app.state.database.calibration_query(key, write)
            success = True
        finally:
            if lease is not None:
                operation_ms = (time.perf_counter() - operation_started) * 1000.0
                try:
                    await app.state.admission.release(
                        lease,
                        query_ms=query_ms,
                        operation_ms=operation_ms,
                        success=success,
                    )
                except AdmissionUnavailable:
                    pass

        response.headers["X-Pod-Name"] = settings.pod_name
        response.headers["X-DB-Acquire-Ms"] = f"{acquire_ms:.6f}"
        response.headers["X-DB-Query-Ms"] = f"{query_ms:.6f}"
        response.headers["X-Admission-Wait-Ms"] = f"{admission_wait_ms:.6f}"
        return {
            "key": key,
            "write": write,
            "cpu_ms": cpu_ms,
            "db_acquire_ms": acquire_ms,
            "db_query_ms": query_ms,
            "admission_wait_ms": admission_wait_ms,
            "pod": settings.pod_name,
        }

    @app.get("/", tags=["service"])
    async def root() -> dict[str, str]:
        return {
            "service": settings.service_name,
            "environment": settings.environment,
            "pod": settings.pod_name,
        }

    return app


app = create_app()
