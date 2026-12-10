import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings


def test_production_rejects_default_jwt_secret() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            app_env="production",
            database_url="postgresql+asyncpg://user:pass@db:5432/prod",
            jwt_secret_key=SecretStr("change-me-in-production-use-at-least-32-chars"),
        )


def test_production_rejects_sqlite_database() -> None:
    with pytest.raises(ValidationError, match="SQLite"):
        Settings(
            app_env="production",
            database_url="sqlite+aiosqlite:///./prod.db",
            jwt_secret_key=SecretStr("a-very-strong-random-secret-key-at-least-32-chars"),
        )


def test_production_accepts_valid_configuration() -> None:
    cfg = Settings(
        app_env="production",
        database_url="postgresql+asyncpg://user:pass@db:5432/prod",
        jwt_secret_key=SecretStr("a-very-strong-random-secret-key-at-least-32-chars"),
    )
    assert cfg.app_env == "production"
    # SecretStr masks secret values in repr/str
    assert "a-very-strong" not in repr(cfg)
