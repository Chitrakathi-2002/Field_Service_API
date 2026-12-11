from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized, validated application configuration loaded from .env."""

    # Application
    app_name: str = "Field Service API"
    app_env: Literal["development", "staging", "production"] = "development"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"

    # Database
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/field_service_db"

    # Authentication / JWT
    jwt_secret_key: SecretStr = Field(
        default=SecretStr("dev-insecure-secret-change-in-production-32chars")
    )
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=30, ge=5, le=1440)
    refresh_token_expire_days: int = Field(default=7, ge=1, le=90)

    # Email / SMTP (optional in development)
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from_email: str | None = None

    # File Storage
    storage_backend: Literal["local", "s3"] = "local"
    storage_bucket: str = "field-service-media"
    storage_access_key: SecretStr | None = None
    storage_secret_key: SecretStr | None = None
    storage_endpoint_url: str | None = None

    # Supabase (Backend-only integration)
    supabase_url: str | None = None
    supabase_publishable_key: SecretStr | None = None
    supabase_service_role_key: SecretStr | None = None

    # CORS
    cors_origins: str = "http://localhost:3000,http://localhost:8080"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        if not self.database_url.strip():
            raise ValueError("DATABASE_URL must not be empty")

        if self.app_env in ("staging", "production"):
            secret = self.jwt_secret_key.get_secret_value()
            if len(secret) < 32 or "change-me" in secret or "dev-insecure" in secret:
                raise ValueError(
                    "JWT_SECRET_KEY must be at least 32 characters and not a default value "
                    "in staging or production."
                )
            if self.database_url.startswith("sqlite"):
                raise ValueError("SQLite is not permitted in staging or production.")
            if self.storage_backend == "s3" and (
                self.storage_access_key is None or self.storage_secret_key is None
            ):
                raise ValueError(
                    "STORAGE_ACCESS_KEY and STORAGE_SECRET_KEY are required when "
                    "STORAGE_BACKEND=s3."
                )
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
