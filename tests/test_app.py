from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import get_settings


def _database_mocks() -> tuple[AsyncMock, AsyncMock, AsyncMock, AsyncMock]:
    connect = AsyncMock()
    ensure_schema = AsyncMock()
    close = AsyncMock()
    ping = AsyncMock(return_value=True)
    return connect, ensure_schema, close, ping


def test_liveness() -> None:
    connect, ensure_schema, close, ping = _database_mocks()
    with (
        patch("app.database.Database.connect", connect),
        patch("app.database.Database.ensure_schema", ensure_schema),
        patch("app.database.Database.close", close),
        TestClient(create_app()) as client,
    ):
        response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_does_not_touch_database_pool() -> None:
    connect, ensure_schema, close, ping = _database_mocks()
    with (
        patch("app.database.Database.connect", connect),
        patch("app.database.Database.ensure_schema", ensure_schema),
        patch("app.database.Database.close", close),
        patch("app.database.Database.ping", ping),
        TestClient(create_app()) as client,
    ):
        response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    ping.assert_not_awaited()


def test_database_health_checks_database() -> None:
    connect, ensure_schema, close, ping = _database_mocks()
    with (
        patch("app.database.Database.connect", connect),
        patch("app.database.Database.ensure_schema", ensure_schema),
        patch("app.database.Database.close", close),
        patch("app.database.Database.ping", ping),
        TestClient(create_app()) as client,
    ):
        response = client.get("/health/db")
    assert response.status_code == 200
    ping.assert_awaited_once()


def test_database_health_returns_503_when_database_is_unavailable() -> None:
    connect, ensure_schema, close, ping = _database_mocks()
    ping.return_value = False
    with (
        patch("app.database.Database.connect", connect),
        patch("app.database.Database.ensure_schema", ensure_schema),
        patch("app.database.Database.close", close),
        patch("app.database.Database.ping", ping),
        TestClient(create_app()) as client,
    ):
        response = client.get("/health/db")
    assert response.status_code == 503
    assert response.json() == {"detail": "database unavailable"}


def test_root_identifies_service(monkeypatch) -> None:
    monkeypatch.setenv("APP_SERVICE_NAME", "test-orders")
    get_settings.cache_clear()
    connect, ensure_schema, close, ping = _database_mocks()
    try:
        with (
            patch("app.database.Database.connect", connect),
            patch("app.database.Database.ensure_schema", ensure_schema),
            patch("app.database.Database.close", close),
            TestClient(create_app()) as client,
        ):
            response = client.get("/")
        assert response.status_code == 200
        assert response.json()["service"] == "test-orders"
    finally:
        get_settings.cache_clear()


def test_db_hold_uses_database_connection() -> None:
    connect, ensure_schema, close, ping = _database_mocks()
    hold = AsyncMock()
    with (
        patch("app.database.Database.connect", connect),
        patch("app.database.Database.ensure_schema", ensure_schema),
        patch("app.database.Database.close", close),
        patch("app.database.Database.hold_connection", hold),
        TestClient(create_app()) as client,
    ):
        response = client.get("/work/db-hold?hold_ms=75&cpu_ms=0")

    assert response.status_code == 200
    assert response.json()["hold_ms"] == 75
    assert response.json()["cpu_ms"] == 0
    hold.assert_awaited_once_with(75)


def test_calibration_uses_database_query() -> None:
    connect, ensure_schema, close, ping = _database_mocks()
    calibration_query = AsyncMock(return_value=(1.25, 4.5))
    with (
        patch("app.database.Database.connect", connect),
        patch("app.database.Database.ensure_schema", ensure_schema),
        patch("app.database.Database.close", close),
        patch("app.database.Database.calibration_query", calibration_query),
        TestClient(create_app()) as client,
    ):
        response = client.get("/work/calibration?key=123&write=false")

    assert response.status_code == 200
    assert response.headers["X-DB-Acquire-Ms"] == "1.250000"
    assert response.headers["X-DB-Query-Ms"] == "4.500000"
    calibration_query.assert_awaited_once_with(123, False)
