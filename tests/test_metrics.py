from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import get_settings


def _database_mocks() -> tuple[AsyncMock, AsyncMock, AsyncMock, AsyncMock]:
    connect = AsyncMock()
    ensure_schema = AsyncMock()
    close = AsyncMock()
    ping = AsyncMock(return_value=True)
    return connect, ensure_schema, close, ping


def _client() -> tuple[TestClient, AsyncMock]:
    connect, ensure_schema, close, ping = _database_mocks()
    database_pool = MagicMock()
    database_pool.get_size.return_value = 3
    database_pool.get_idle_size.return_value = 2
    database_pool.get_max_size.return_value = 20
    patches = (
        patch("app.database.Database.connect", connect),
        patch("app.database.Database.ensure_schema", ensure_schema),
        patch("app.database.Database.close", close),
        patch("app.database.Database.ping", ping),
    )
    for item in patches:
        item.start()
    client = TestClient(create_app())
    client.__enter__()
    client.app.state.database.pool = database_pool
    original_exit = client.__exit__

    def exit_client(*args: object) -> None:
        original_exit(*args)
        for item in reversed(patches):
            item.stop()

    client.close_with_patches = exit_client  # type: ignore[attr-defined]
    return client, ping


def test_metrics_exposes_http_and_pool_metrics() -> None:
    client, _ = _client()
    try:
        assert client.get("/health/live").status_code == 200
        response = client.get("/metrics")
        assert response.status_code == 200
        assert "http_requests_total" in response.text
        assert 'path="/health/live"' in response.text
        assert "db_pool_size 3.0" in response.text
        assert "db_pool_idle_connections 2.0" in response.text
        assert "db_pool_max_connections 20.0" in response.text
    finally:
        client.close_with_patches(None, None, None)  # type: ignore[attr-defined]
