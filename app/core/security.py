import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
from pwdlib import PasswordHash

from app.core.config import settings

password_hasher = PasswordHash.recommended()

# Verified against when the account does not exist, so a failed login takes the same time
# whether or not the email is registered (prevents user enumeration by timing).
_DUMMY_HASH = password_hasher.hash("timing-equalisation-placeholder")

PASSWORD_MIN_LENGTH = 8
_PASSWORD_RULES = (
    (re.compile(r"[A-Za-z]"), "at least one letter"),
    (re.compile(r"\d"), "at least one digit"),
)


def password_policy_violation(password: str) -> str | None:
    """Return a human-readable reason if the password is too weak, else None."""
    if len(password) < PASSWORD_MIN_LENGTH:
        return f"Password must be at least {PASSWORD_MIN_LENGTH} characters"
    missing = [desc for pattern, desc in _PASSWORD_RULES if not pattern.search(password)]
    if missing:
        return "Password must contain " + " and ".join(missing)
    return None


def validate_password_strength(password: str) -> str:
    """Pydantic-friendly validator: raises ValueError with the policy message."""
    reason = password_policy_violation(password)
    if reason:
        raise ValueError(reason)
    return password


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2."""
    return password_hasher.hash(password)


def verify_password(plain_password: str, hashed_password: str | None) -> bool:
    """Verify a plaintext password against a stored hash (constant-ish time if no hash)."""
    if hashed_password is None:
        password_hasher.verify(plain_password, _DUMMY_HASH)
        return False
    return password_hasher.verify(plain_password, hashed_password)


def hash_token(raw_token: str) -> str:
    """SHA-256 hex digest used to store one-time tokens without keeping the secret."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_url_token() -> str:
    return secrets.token_urlsafe(32)


def _create_token(
    subject: str,
    token_type: str,
    expires_delta: timedelta,
    *,
    jti: UUID | None = None,
    extra_claims: dict[str, Any] | None = None,
) -> tuple[str, datetime]:
    now = datetime.now(UTC)
    expires_at = now + expires_delta
    payload: dict[str, Any] = {
        "sub": subject,
        "type": token_type,
        "jti": str(jti or uuid4()),
        "iat": now,
        "exp": expires_at,
    }
    if extra_claims:
        payload.update(extra_claims)
    token = jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return token, expires_at


def create_access_token(user_id: str, role: str) -> str:
    """Create a short-lived JWT access token."""
    token, _ = _create_token(
        subject=user_id,
        token_type="access",
        expires_delta=timedelta(minutes=settings.access_token_expire_minutes),
        extra_claims={"role": role},
    )
    return token


@dataclass(frozen=True, slots=True)
class IssuedRefreshToken:
    token: str
    jti: UUID
    expires_at: datetime


def create_refresh_token(user_id: str) -> IssuedRefreshToken:
    """Create a refresh token. The caller must persist ``jti`` so it can be rotated/revoked."""
    jti = uuid4()
    token, expires_at = _create_token(
        subject=user_id,
        token_type="refresh",
        expires_delta=timedelta(days=settings.refresh_token_expire_days),
        jti=jti,
    )
    return IssuedRefreshToken(token=token, jti=jti, expires_at=expires_at)


def decode_token(token: str) -> dict[str, Any]:
    """Decode and validate a JWT token. Raises jwt.PyJWTError on failure."""
    return jwt.decode(
        token,
        settings.jwt_secret_key.get_secret_value(),
        algorithms=[settings.jwt_algorithm],
    )
