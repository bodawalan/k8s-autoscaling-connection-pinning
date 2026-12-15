from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration shared by the experiment service."""

    service_name: str = "orders"
    environment: str = "development"
    pod_name: str = "local"
    database_url: str = "postgresql://postgres:postgres@localhost:5432/autoscaling"
    database_pool_min_size: int = 1
    database_pool_max_size: int = 20
    database_command_timeout_seconds: float = 5.0
    database_startup_retry_seconds: float = 60.0
    database_startup_retry_interval_seconds: float = 1.0
    admission_controller_url: str | None = None
    admission_request_timeout_seconds: float = 10.0

    model_config = SettingsConfigDict(env_prefix="APP_", env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
