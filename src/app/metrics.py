from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

HTTP_REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests completed by the service.",
    ("method", "path", "status"),
)
HTTP_REQUEST_DURATION = Histogram(
    "http_request_duration_seconds",
    "End-to-end HTTP request duration.",
    ("method", "path"),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)
DB_POOL_SIZE = Gauge("db_pool_size", "Current asyncpg pool size.")
DB_POOL_IDLE = Gauge("db_pool_idle_connections", "Idle asyncpg connections in the pool.")
DB_POOL_MAX = Gauge("db_pool_max_connections", "Configured asyncpg maximum pool size.")
ADMISSION_WAIT = Histogram(
    "db_admission_wait_seconds",
    "Time spent waiting for the B5 global database admission gate.",
    buckets=(0.001, 0.005, 0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


def _route_path(request: Request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", "unmatched")


def install_metrics(app: FastAPI) -> None:
    @app.middleware("http")
    async def record_request(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            path = _route_path(request)
            HTTP_REQUESTS.labels(request.method, path, str(status_code)).inc()
            HTTP_REQUEST_DURATION.labels(request.method, path).observe(time.perf_counter() - started)

    @app.get("/metrics", include_in_schema=False)
    async def metrics(request: Request) -> Response:
        database = getattr(request.app.state, "database", None)
        pool = getattr(database, "pool", None)
        if pool is not None:
            DB_POOL_SIZE.set(pool.get_size())
            DB_POOL_IDLE.set(pool.get_idle_size())
            DB_POOL_MAX.set(pool.get_max_size())
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


def observe_admission_wait(wait_ms: float) -> None:
    ADMISSION_WAIT.observe(max(0.0, wait_ms) / 1000.0)
