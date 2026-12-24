from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized, validated application configuration loaded from .env."""

    # Application
    app_name: str = "Field Service API"
    app_env: Literal["development", "staging", "production"] = "development"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    app_version: str = "0.3.0"

    # Observability
    service_name: str = "api"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "text"] = "text"
    slow_request_ms: int = Field(default=1000, ge=50)
    metrics_port: int | None = Field(default=None, ge=1024, le=65535)

    # Background worker
    worker_poll_seconds: float = Field(default=2.0, ge=0.1, le=60)
    worker_heartbeat_seconds: int = Field(default=15, ge=5, le=300)
    worker_heartbeat_file: str = "/tmp/field-service-worker-heartbeat"  # noqa: S108
    worker_stale_after_seconds: int = Field(default=90, ge=15)
    job_timeout_seconds: int = Field(default=300, ge=5)
    job_lock_timeout_minutes: int = Field(default=15, ge=1)
    job_retention_days: int = Field(default=14, ge=1)

    # Database
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/field_service_db"

    # Authentication / JWT
    jwt_secret_key: SecretStr = Field(
        default=SecretStr("dev-insecure-secret-change-in-production-32chars")
    )
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=15, ge=5, le=1440)
    refresh_token_expire_days: int = Field(default=7, ge=1, le=90)
    password_reset_token_minutes: int = Field(default=15, ge=5, le=120)

    # Login protection
    login_max_failed_attempts: int = Field(default=5, ge=3, le=20)
    login_lockout_minutes: int = Field(default=15, ge=1, le=1440)
    rate_limit_enabled: bool = True
    rate_limit_login_per_minute: int = Field(default=10, ge=1)
    rate_limit_public_per_minute: int = Field(default=5, ge=1)
    rate_limit_downloads_per_minute: int = Field(default=10, ge=1)  # per user

    # Business rules
    business_timezone: str = "Asia/Kolkata"
    public_app_url: str = "http://localhost:8080"
    # Colours of the PDF and Excel files (v1, v2...); empty means the standard theme
    app_theme: str = ""

    # Email / SMTP (optional in development)
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from_email: str | None = None
    smtp_starttls: bool = True  # false only for a local catcher such as Mailpit

    # Push Notifications (Firebase Cloud Messaging)
    push_provider: Literal["log", "fcm"] = "log"
    firebase_credentials_path: str | None = None

    # File Storage
    storage_backend: Literal["local", "s3"] = "local"
    storage_bucket: str = "field-service-media"
    storage_access_key: SecretStr | None = None
    storage_secret_key: SecretStr | None = None
    storage_endpoint_url: str | None = None

    # CORS
    cors_origins: str = "http://localhost:3000,http://localhost:8080"

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        if not self.database_url.strip():
            raise ValueError("DATABASE_URL must not be empty")
        try:
            ZoneInfo(self.business_timezone)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"Unknown BUSINESS_TIMEZONE: {self.business_timezone}") from exc

        if self.app_env in ("staging", "production"):
            secret = self.jwt_secret_key.get_secret_value()
            if len(secret) < 32 or "change-me" in secret or "dev-insecure" in secret:
                raise ValueError(
                    "JWT_SECRET_KEY must be at least 32 characters and not a default value "
                    "in staging or production."
                )
            if self.database_url.startswith("sqlite"):
                raise ValueError("SQLite is not permitted in staging or production.")
            if self.smtp_host and not self.smtp_starttls:
                raise ValueError("SMTP_STARTTLS must be true in staging or production.")
            if self.storage_backend == "s3" and (
                self.storage_access_key is None or self.storage_secret_key is None
            ):
                raise ValueError(
                    "STORAGE_ACCESS_KEY and STORAGE_SECRET_KEY are required when "
                    "STORAGE_BACKEND=s3."
                )
        return self

    @property
    def dev_tools_enabled(self) -> bool:
        """Diagnostic endpoints (e.g. enqueue a test job) exist only outside production."""
        return self.app_env != "production"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.business_timezone)

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
