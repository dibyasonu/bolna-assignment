from urllib.parse import quote

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    """Application settings, read from environment variables (case-insensitive)."""

    app_name: str = "Usage Events Service"
    app_env: str = "development"
    log_level: str = "INFO"
    # Bearer token for /v1/admin; only the platform operator has it.
    admin_api_key: SecretStr

    # Same variables the Postgres container reads. docker compose sets
    # POSTGRES_HOST=db for the app containers; on the host it's localhost.
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "postgres"
    postgres_password: SecretStr
    postgres_db: str = "usage_events"
    sql_echo: bool = False
    # Postgres cancels any single statement from the API that runs longer.
    statement_timeout_ms: int = 5000

    # Redis holds the per-tenant limit counters, shared by every API worker.
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_password: SecretStr
    redis_db: int = 0

    # Per-tenant requests per second (src/core/rate_limit.py).
    # Load tests set them sky-high (`make api-loadtest`).
    rate_limit_reads_per_second: int = 100
    rate_limit_writes_per_second: int = 200

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
    )

    @property
    def database_url(self) -> URL:
        """Async SQLAlchemy URL built from the POSTGRES_* settings."""
        return URL.create(
            "postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def redis_url(self) -> str:
        """redis:// URL built from the REDIS_* settings."""
        password = quote(self.redis_password.get_secret_value(), safe="")
        host, port, db = self.redis_host, self.redis_port, self.redis_db
        return f"redis://:{password}@{host}:{port}/{db}"


# Built once, on first import; every module shares this instance.
settings = Settings()
