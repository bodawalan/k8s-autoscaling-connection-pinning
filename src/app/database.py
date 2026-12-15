from __future__ import annotations

import time
from dataclasses import dataclass

import asyncpg

from .settings import Settings


@dataclass(slots=True)
class Database:
    """Owns the asyncpg pool used by a service process."""

    settings: Settings
    pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        if self.pool is not None:
            return
        self.pool = await asyncpg.create_pool(
            dsn=self.settings.database_url,
            min_size=self.settings.database_pool_min_size,
            max_size=self.settings.database_pool_max_size,
            command_timeout=self.settings.database_command_timeout_seconds,
            server_settings={"application_name": self.settings.pod_name},
        )

    async def close(self) -> None:
        if self.pool is None:
            return
        await self.pool.close()
        self.pool = None

    async def ping(self) -> bool:
        if self.pool is None:
            return False
        try:
            async with self.pool.acquire() as connection:
                return bool(await connection.fetchval("SELECT 1"))
        except (asyncpg.PostgresError, OSError, TimeoutError):
            return False

    async def hold_connection(self, hold_ms: int) -> None:
        """Hold one leased PostgreSQL connection for a controlled pilot interval."""

        if self.pool is None:
            raise RuntimeError("database pool is not connected")
        if hold_ms < 0:
            raise ValueError("hold_ms cannot be negative")
        async with self.pool.acquire() as connection:
            await connection.execute("SELECT pg_sleep($1::double precision)", hold_ms / 1000.0)

    async def calibration_query(self, key: int, write: bool) -> tuple[float, float]:
        """Run the deterministic calibration query and return acquire/query milliseconds."""

        if self.pool is None:
            raise RuntimeError("database pool is not connected")

        acquire_started = time.perf_counter()
        async with self.pool.acquire() as connection:
            acquired_at = time.perf_counter()
            if write:
                await connection.fetchval(
                    """
                    UPDATE calibration_accounts
                    SET balance = balance + 1,
                        version = version + 1,
                        updated_at = NOW()
                    WHERE id = $1
                    RETURNING version
                    """,
                    key,
                )
            else:
                shard_key = key % 100
                await connection.fetchrow(
                    """
                    SELECT
                        COUNT(*) AS row_count,
                        SUM(balance) AS balance_sum,
                        MAX(version) AS max_version,
                        SUM(LENGTH(payload)) AS payload_bytes
                    FROM calibration_accounts
                    WHERE shard_key = $1
                    """,
                    shard_key,
                )
            finished_at = time.perf_counter()

        return (
            (acquired_at - acquire_started) * 1000.0,
            (finished_at - acquired_at) * 1000.0,
        )

    async def ensure_schema(self) -> None:
        if self.pool is None:
            raise RuntimeError("database pool is not connected")
        async with self.pool.acquire() as connection:
            await connection.execute(SCHEMA_SQL)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS experiment_items (
    id BIGSERIAL PRIMARY KEY,
    service_name TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS experiment_items_created_at_idx
    ON experiment_items (created_at);
"""
