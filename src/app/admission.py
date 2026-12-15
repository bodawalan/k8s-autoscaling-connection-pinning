from __future__ import annotations

from dataclasses import dataclass

import httpx


class AdmissionUnavailable(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Lease:
    token: str
    wait_ms: float
    gate_limit: int


class AdmissionClient:
    def __init__(self, base_url: str, timeout_seconds: float = 10.0) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout_seconds,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def acquire(self) -> Lease:
        try:
            response = await self._client.post("/lease/acquire")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise AdmissionUnavailable(str(exc)) from exc
        payload = response.json()
        return Lease(
            token=str(payload["token"]),
            wait_ms=float(payload["wait_ms"]),
            gate_limit=int(payload["gate_limit"]),
        )

    async def release(
        self,
        lease: Lease,
        *,
        query_ms: float,
        operation_ms: float,
        success: bool,
    ) -> None:
        try:
            response = await self._client.post(
                "/lease/release",
                json={
                    "token": lease.token,
                    "query_ms": query_ms,
                    "operation_ms": operation_ms,
                    "success": success,
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise AdmissionUnavailable(str(exc)) from exc
